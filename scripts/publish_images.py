#!/usr/bin/env python3
"""Prepare the project photographs for the public site. Runs in the deploy
workflow, before build.mjs, on the runner's own checkout. The repository keeps
its originals under their old names; only the published copy is changed.

For every photo used in data.js:
  * name       PROJECT-NAME_TUNK_07, numbered as they appear on the project page
  * size       WebP at 800 / 1200 / 1600 px and one larger copy (2000 px on the long side,
               2200 px wide for the cover), in folders so the file name stays clean:
                 assets/projects/<slug>/1200/PROJECT-NAME_TUNK_07.webp
               plus one 1600 px JPEG for search engines and link previews
  * metadata   studio, photographer and "all rights reserved" written in the file
Photos not used on any page are not published. Paths in data.js, img-variants.js
and index.html are rewritten to match.

    python3 scripts/publish_images.py <folder>     needs Pillow; never on the repository itself
"""
import hashlib, io, json, os, re, shutil, sys, unicodedata
from concurrent.futures import ProcessPoolExecutor
from xml.sax.saxutils import escape
from PIL import Image, ImageCms, ImageOps

if len(sys.argv) < 2:
    sys.exit(__doc__)
ROOT = os.path.abspath(sys.argv[1])
if os.path.isdir(os.path.join(ROOT, '.git')) and not os.environ.get('GITHUB_ACTIONS'):
    sys.exit('publish_images: this rewrites and removes files; run it on a copy, not on the repository')
CACHE = os.path.join(ROOT, '.webp-cache')   # kept between deploys
SMALL, LONG, COVER, JPEG = (800, 1200, 1600), 2000, 2200, 1600
SETTINGS = f'v2-{SMALL}-{LONG}-{COVER}-{JPEG}-q80'
PHOTO = re.compile(r'\.(jpe?g|png|webp|gif)$', re.I)
Image.MAX_IMAGE_PIXELS = None


def file_name(name):
    name = name.replace('ı', 'i').replace('Ä', 'AE').replace('ä', 'ae')
    name = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().upper()
    return re.sub(r'[^A-Z0-9]+', '-', name).strip('-')


def projects(js):
    """slug, name, photographer and the photos in page order (cover first)."""
    marks = list(re.finditer(r'\bslug: "([^"]+)",\s*name: ("(?:\\.|[^"\\])*")', js))
    if len(marks) != len(re.findall(r'\bslug: "', js)):
        sys.exit('publish_images: a project in data.js has no readable name')
    for k, m in enumerate(marks):
        entry = js[m.start():marks[k + 1].start() if k + 1 < len(marks) else len(js)]
        entry = re.sub(r'(?m)^\s*//.*$', '', entry)
        who = re.search(r'photographer: ("(?:\\.|[^"\\])*")', entry)
        srcs = [s for s in dict.fromkeys(re.findall(r'"(assets/projects/[^"]+)"', entry)) if PHOTO.search(s)]
        cover = re.search(r'\bhero: "([^"]+)"', entry)
        yield m[1], json.loads(m[2]), json.loads(who[1]) if who else '', srcs, cover[1] if cover else None


def rights(name, who):
    owner = 'TUNK' if who in ('', 'TUNK') else f'TUNK / Photography: {who}'
    return f'{name} by TUNK', who or 'TUNK', f'© {owner}. All rights reserved. Tüm hakları saklıdır. tunkstudio.com'


def metadata(name, who):
    title, creator, notice = rights(name, who)
    exif = Image.Exif()
    exif[0x010E], exif[0x013B], exif[0x8298] = (
        s.encode('utf-8') for s in (title, creator, notice))
    alt = lambda s: f'<rdf:Alt><rdf:li xml:lang="x-default">{escape(s)}</rdf:li></rdf:Alt>'
    xmp = ('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
           '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
           'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:xmpRights="http://ns.adobe.com/xap/1.0/rights/" '
           'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" xmpRights:Marked="True" '
           'xmpRights:WebStatement="https://tunkstudio.com/contact" photoshop:Credit="TUNK">'
           f'<dc:title>{alt(title)}</dc:title><dc:rights>{alt(notice)}</dc:rights>'
           f'<dc:creator><rdf:Seq><rdf:li>{escape(creator)}</rdf:li></rdf:Seq></dc:creator>'
           '</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
    return exif.tobytes(), xmp.encode('utf-8')


def load(path):
    im = ImageOps.exif_transpose(Image.open(path))
    icc = im.info.get('icc_profile')
    if icc and im.mode in ('RGB', 'CMYK', 'L'):   # wide-gamut or CMYK photos: same colours, in sRGB
        try:
            im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                           ImageCms.createProfile('sRGB'), outputMode='RGB')
        except ImageCms.PyCMSError:
            pass
    if im.mode in ('RGBA', 'LA', 'P'):   # transparent areas stay white, as on the page
        im = im.convert('RGBA')
        im = Image.alpha_composite(Image.new('RGBA', im.size, 'white'), im)
    im = im.convert('RGB')
    im.info.clear()
    return im


def animation(src, path, raw, folder, name):
    """GIFs keep their file under the new name, with an animated WebP that is far lighter."""
    im = Image.open(path)
    kept = os.path.join(CACHE, hashlib.sha1(raw + SETTINGS.encode()).hexdigest()[:24] + '-anim.webp')
    if not os.path.exists(kept):
        im.save(kept + '.tmp', 'WEBP', save_all=True, quality=70, method=3)
        os.replace(kept + '.tmp', kept)
    w, h = im.size
    dst, light = f'{folder}/{name}.gif', f'{folder}/{w}/{name}.webp'
    if os.path.getsize(kept) >= len(raw):
        return src, dst, [(path, dst)], [w, h, None], len(raw)
    return src, dst, [(path, dst), (kept, light)], [w, h, None, [[light, w]]], os.path.getsize(kept)


def make(job):
    src, folder, name, title, who, cover = job
    path = os.path.join(ROOT, src)
    raw = open(path, 'rb').read()
    if src.lower().endswith('.gif'):
        return animation(src, path, raw, folder, name)
    key = hashlib.sha1(raw + json.dumps([SETTINGS, title, who, cover]).encode()).hexdigest()[:24]
    note = os.path.join(CACHE, key + '.json')
    if not os.path.exists(note):
        im, (exif, xmp) = load(path), metadata(title, who)
        w, h = im.size
        full = min(w, COVER) if cover else round(w * min(1, LONG / max(w, h)))
        widths = [s for s in SMALL if s < full * .87] + [full]
        fit = lambda n: im if n == w else im.resize((n, max(1, round(h * n / w))), Image.LANCZOS)
        for n in widths:
            fit(n).save(os.path.join(CACHE, f'{key}-{n}.webp'), 'WEBP', quality=80, method=4, exif=exif, xmp=xmp)
        fit(round(w * min(1, JPEG / max(w, h)))).save(os.path.join(CACHE, f'{key}.jpg'), 'JPEG', quality=78,
                                                      optimize=True, progressive=True, dpi=(72, 72), exif=exif, xmp=xmp)
        with open(note, 'w') as f:
            json.dump([w, h, widths], f)
    w, h, widths = json.load(open(note))
    dst = f'{folder}/{name}.jpg'
    webp = [[f'{folder}/{n}/{name}.webp', n] for n in widths]
    copies = [(os.path.join(CACHE, f'{key}.jpg'), dst)] + \
             [(os.path.join(CACHE, f'{key}-{n}.webp'), p) for p, n in webp]
    return src, dst, copies, [w, h, None, webp], os.path.getsize(copies[-1][0])


def main():
    os.makedirs(CACHE, exist_ok=True)
    read = lambda f: open(os.path.join(ROOT, f), encoding='utf-8').read()
    js = read('data.js')
    jobs, taken = [], set()
    for slug, name, who, srcs, cover in projects(js):
        for n, src in enumerate([s for s in srcs if s not in taken], 1):
            taken.add(src)
            jobs.append((src, f'assets/projects/{slug}', f'{file_name(name)}_TUNK_{n:02d}', name, who, src == cover))
    with ProcessPoolExecutor() as pool:
        done = list(pool.map(make, jobs, chunksize=4))
    before = sum(os.path.getsize(os.path.join(ROOT, d[0])) for d in done)

    # publish into a fresh folder, then swap: nothing unused or under an old name is left behind
    new = os.path.join(ROOT, 'assets/projects.new')
    shutil.rmtree(new, ignore_errors=True)
    for _, _, copies, _, _ in done:
        for a, b in copies:
            b = os.path.join(ROOT, b.replace('assets/projects/', 'assets/projects.new/', 1))
            os.makedirs(os.path.dirname(b), exist_ok=True)
            shutil.copyfile(a, b)
    for v in set(re.findall(r'assets/projects/[^"\'\s]+\.(?:mp4|webm|mov)', js)):
        b = os.path.join(ROOT, v.replace('assets/projects/', 'assets/projects.new/', 1))
        os.makedirs(os.path.dirname(b), exist_ok=True)
        shutil.copyfile(os.path.join(ROOT, v), b)
    shutil.rmtree(os.path.join(ROOT, 'assets/projects'))
    os.rename(new, os.path.join(ROOT, 'assets/projects'))

    names = {d[0]: d[1] for d in done}
    for src, dst in list(names.items()):   # the old phone copy, used for link previews
        names.setdefault(os.path.splitext(src)[0] + '.w1200.jpg', dst)
    for f in ('data.js', 'index.html'):
        text = re.sub(r'assets/projects/[^"\'\s?)<>]+\.(?:jpe?g|png|webp|gif)', lambda m: names.get(m[0], m[0]),
                      read(f), flags=re.I)
        lost = [p for p in re.findall(r'assets/projects/[^"\'\s?)<>]+\.\w+', text) if not os.path.exists(os.path.join(ROOT, p))]
        if lost:
            sys.exit(f'publish_images: {f} points at missing files: {lost[:5]}')
        open(os.path.join(ROOT, f), 'w', encoding='utf-8').write(text)
    with open(os.path.join(ROOT, 'assets/img-variants.js'), 'w', encoding='utf-8') as f:
        f.write('/* generated by scripts/publish_images.py: src -> [width, height, null, WebP copies] */\nwindow.IMG_VARIANTS = {\n'
                + ',\n'.join(f'  {json.dumps(d[1])}: {json.dumps(d[3])}' for d in done) + '\n};\n')
    print(f'publish_images: {len(done)} photos, {before / 2**20:.0f} MB -> {sum(d[4] for d in done) / 2**20:.0f} MB at full size')


if __name__ == '__main__':
    main()
