import subprocess
import sys
"""Independent content-conservation and static-release checks."""
import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
COVER_ROWS={row['path'].rstrip('/'):row for row in json.loads((ROOT/'content/article-images.json').read_text())['articles']}
OUT = ROOT / 'dist'
parser = argparse.ArgumentParser()
parser.add_argument('--production', action='store_true')
parser.add_argument('--output', type=Path, default=OUT)
parser.add_argument('--report', type=Path, default=ROOT / 'content/verification.json')
parser.add_argument('--base-path', default='')
args = parser.parse_args()
OUT = args.output.resolve()
runtime=Path.home()/".local/share/site-image-gate/venv/bin/python"
subprocess.run([str(runtime) if runtime.is_file() else sys.executable,str(ROOT/".article-images/gate.py"),"--root",str(OUT)],check=True)
pages = json.loads((ROOT/'content/source-pages.json').read_text())
article_lookup = {p['path']:p for p in pages}
for file in (ROOT/'content/posts').glob('*.json'):
    p=json.loads(file.read_text()); article_lookup[p['path']]=p
media = json.loads((ROOT/'content/media-manifest.json').read_text())
thumbnail_assets = json.loads((ROOT/'content/thumbnail-assets.json').read_text())
thumbnail_overrides = json.loads((ROOT/'content/thumbnail-overrides.json').read_text())
routes = json.loads((ROOT/'content/route-manifest.json').read_text())
member_updates = json.loads((ROOT/'content/member-updates.json').read_text())
roster_additions = json.loads((ROOT/'content/roster-additions.json').read_text())
link_corrections = json.loads((ROOT/'content/link-corrections.json').read_text())['links']
article_aliases = json.loads((ROOT/'content/article-aliases.json').read_text())
list_aliases = {
    '/_blog': '/newsevents',
    '/blog/categories': '/newsevents',
    '/blog/categories/news-1175894': '/newsevents',
    '/blog/categories/member-1155238': '/member',
}
published_pages = [p for p in pages if p['path'] not in article_aliases]
failures = []
checks = []
def check(ok, kind, detail):
    row = {'check':kind,'detail':detail,'pass':bool(ok)}
    checks.append(row)
    if not ok: failures.append(row)

def normalize(text): return re.sub(r'\s+', '', text)
def normalized_href(href, origin):
    u = urlsplit(urljoin(origin, href))
    host = 'preview.invalid' if u.netloc in {'www.pngesports.com','pngesports.com'} else u.netloc
    path = u.path.rstrip('/') or '/'
    if host == 'preview.invalid':
        path = article_aliases.get(path, path)
    return u._replace(path=path, netloc=host).geturl()

for alias, target in article_aliases.items():
    original = article_lookup[alias]
    canonical = article_lookup[target]
    check(
        original['type'] == canonical['type'] == 'article'
        and all(original[key] == canonical[key] for key in ('title', 'source_text', 'links', 'images')),
        'alias_preserves_article', alias,
    )
    redirect = BeautifulSoup((OUT / alias.lstrip('/') / 'index.html').read_text(), 'html.parser')
    refresh = redirect.select_one('meta[http-equiv="refresh"]')
    canonical_link = redirect.select_one('link[rel="canonical"]')
    check(alias not in routes and target in routes, 'alias_routes', alias)
    check(refresh and refresh.get('content') == f'0; url={target}/', 'alias_redirect', alias)
    check(
        canonical_link and canonical_link.get('href') == f'https://www.pngesports.com{target}/',
        'alias_canonical', alias,
    )

for p in published_pages:
    check(p['path'] in routes, 'source_route', p['path'])
    if p['type'] != 'article': continue
    file = OUT/routes[p['path']]['file']
    soup = BeautifulSoup(file.read_text(), 'html.parser')
    body = soup.select_one('[data-source-body]')
    check(body and normalize(body.get_text(' ',strip=True)) == normalize(p['source_text']), 'article_text', p['path'])
    oldlinks = Counter()
    expected_unlinked = Counter()
    for source_link in p['links']:
        original = urljoin(p['url'],source_link['href'])
        correction = link_corrections.get(original)
        if correction and p['path'] not in correction['occurrences']:
            correction = None
        if correction and correction['action'] == 'unlink':
            expected_unlinked[original] += 1
        else:
            target = correction['target'] if correction else original
            oldlinks[normalized_href(target,p['url'])] += 1
    newlinks = Counter(normalized_href(x['href'],'https://preview.invalid'+p['path']+'/') for x in body.select('a[href]'))
    check(oldlinks == newlinks, 'article_links', {'path':p['path'],'missing':list((oldlinks-newlinks).elements()),'extra':list((newlinks-oldlinks).elements())})
    actual_unlinked = Counter(x['data-original-href'] for x in body.select('span.historical-link[data-original-href]'))
    check(actual_unlinked == expected_unlinked, 'reviewed_unlinked_references_retained', p['path'])
    check(all(not x.has_attr('href') and not x.select('a[href]') for x in body.select('.historical-link')), 'unlinked_references_not_clickable',p['path'])
    check(bool(soup.select_one('[data-link-maintenance]')) == bool(expected_unlinked), 'link_maintenance_note',p['path'])
    oldimages = Counter(media[x['url']]['local'] for x in p['images'])
    newimages = Counter(unquote(urlsplit(urljoin('https://preview.invalid'+p['path']+'/',x['src'])).path).lstrip('/') for x in body.select('img[src]'))
    check(oldimages == newimages, 'article_images',p['path'])

for url,entry in media.items():
    file = ROOT/entry.get('local','missing')
    check(entry['status']=='ok' and file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest()==entry.get('sha256'), 'media_checksum',url)

missing_covers = {p['path'] for p in pages if p['type']=='article' and (not p['cover'] or p['cover'].endswith('/images/icons/transparent.png'))}
check(set(thumbnail_overrides)==missing_covers, 'all_missing_thumbnails_covered', {'missing':sorted(missing_covers-set(thumbnail_overrides)),'unexpected':sorted(set(thumbnail_overrides)-missing_covers)})
for key,entry in thumbnail_assets.items():
    file = ROOT/entry['local']
    check(file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest()==entry['sha256'], 'thumbnail_checksum',key)
    check((OUT/entry['local']).read_bytes()==file.read_bytes(), 'thumbnail_distributed',key)
for p in (p for p in published_pages if p['type']=='article'):
    override = thumbnail_overrides.get(p['path'])
    expected = COVER_ROWS[p['path'].rstrip('/')]['image'].lstrip('/') if p['path'].rstrip('/') in COVER_ROWS else thumbnail_assets[override['asset']]['local'] if override else media[p['cover']]['local']
    soup = BeautifulSoup((OUT/routes[p['path']]['file']).read_text(),'html.parser')
    image_url = 'https://www.pngesports.com/'+expected
    check(soup.select_one('meta[property="og:image"]')['content']==image_url, 'article_cover_matches',p['path'])
    check(soup.select_one('meta[name="twitter:image"]')['content']==image_url, 'twitter_cover_matches',p['path'])
    structured=json.loads(soup.select_one('script[type="application/ld+json"]').string)
    if structured['@type']=='NewsArticle':
        check(structured['image']==image_url,'structured_cover_matches',p['path'])
    if override:
        check(override['source_cover']==p['cover'],'only_missing_cover_overridden',p['path'])
for route in ['/newsevents','/_blog','/blog/categories/news-1175894','/blog/categories']:
    soup=BeautifulSoup((OUT/routes[route]['file']).read_text(),'html.parser')
    seen=set()
    for card in soup.select('[data-news]'):
        path=urlsplit(urljoin('https://preview.invalid'+route+'/',card.select_one('h3 a')['href'])).path.rstrip('/')
        p=article_lookup[path]
        override=thumbnail_overrides.get(path)
        expected=COVER_ROWS[path]['image'].lstrip('/') if path in COVER_ROWS else thumbnail_assets[override['asset']]['local'] if override else (media[p['cover']]['local'] if p['cover'] else 'assets/hero-logo.png')
        actual=urlsplit(urljoin('https://preview.invalid'+route+'/',card.select_one('.news-cover img')['src'])).path.lstrip('/')
        check(actual==expected,'news_card_cover_matches',{'listing':route,'article':path})
        if override: seen.add(path)
    check(seen == missing_covers - article_aliases.keys(), 'all_editorial_covers_listed', route)

for path,entry in routes.items():
    file = OUT/entry['file']; html = file.read_text(); soup=BeautifulSoup(html,'html.parser')
    check(len(soup.find_all('h1'))==1, 'single_h1',path)
    check(soup.title and len(soup.title.get_text())>5,'page_title',path)
    expected_robots = 'index,follow' if args.production and path != '/404' else 'noindex,nofollow'
    check(soup.find('meta',attrs={'name':'robots'}).get('content') == expected_robots, 'indexing_policy', path)
    expected = 'https://www.pngesports.com' + list_aliases.get(path, path).rstrip('/') + '/'
    check([el.get('href') for el in soup.select('link[rel~="canonical"]')] == [expected], 'canonical_url', path)
    check([el.get('content') for el in soup.select('meta[property="og:url"]')] == [expected], 'share_url', path)
    if path in list_aliases:
        other = BeautifulSoup((OUT/routes[list_aliases[path]]['file']).read_text(), 'html.parser')
        def content_of(doc, route):
            base = 'https://www.pngesports.com' + route + '/'
            return (list(doc.main.stripped_strings), [urljoin(base, tag.get('href') or tag.get('src'))
                    for tag in doc.select('main a[href], main img[src]')])
        check(content_of(soup, path) == content_of(other, list_aliases[path]), 'same_list_content', path)
    check(not re.search(r'\{\{[A-Z_]+\}\}',html),'no_template_tokens',path)
    check(not soup.select('script[src^="http"],iframe'),'no_platform_script_or_embed',path)
    ids = [x['id'] for x in soup.select('[id]')]
    check(len(ids)==len(set(ids)), 'unique_ids',path)
    active_links = [a['href'] for a in soup.select('a[href]')]
    check(
        not any(
            url.netloc == 'www.pngesports.com' and url.path.rstrip('/') in (article_aliases.keys() | list_aliases.keys())
            for url in (urlsplit(urljoin('https://www.pngesports.com' + path.rstrip('/') + '/', href))
                        for href in active_links if not href.startswith('#'))
        ),
        'no_internal_alias_links', path,
    )
    check(not any(url in link_corrections for url in active_links), 'no_reviewed_broken_destinations',path)
    check(not any((urlsplit(url).hostname or '').endswith('strikingly.com') for url in active_links), 'no_retired_platform_destinations',path)
    for tag in soup.select('a[href],img[src],script[src],link[href]'):
        value=tag.get('href') or tag.get('src'); u=urlsplit(value)
        if u.scheme or u.netloc:continue
        dest = urlsplit(urljoin('https://preview.invalid'+path.rstrip('/')+'/',value))
        target=OUT/unquote(dest.path).lstrip('/')
        if target.is_dir(): target=target/'index.html'
        check(target.is_file(),'local_target',{'page':path,'url':value})
        if dest.fragment and target.suffix=='.html' and target.exists():
            check(BeautifulSoup(target.read_text(),'html.parser').find(id=unquote(dest.fragment)) is not None,'fragment_target',{'page':path,'url':value})
    for img in soup.select('img'):
        check(img.has_attr('alt'),'image_alt',path)
    for structured in soup.select('script[type="application/ld+json"]'):
        try:json.loads(structured.string);valid=True
        except Exception:valid=False
        check(valid,'structured_data',path)

for url,correction in link_corrections.items():
    occurrences = {}
    for p in pages:
        if p['type'] != 'article': continue
        count = sum(urljoin(p['url'],a['href']) == url for a in p['links'])
        if count: occurrences[p['path']] = count
    check(occurrences == correction['occurrences'], 'link_correction_source_scope',url)
    check(correction['action'] in {'replace','unlink'}, 'link_correction_action',url)
    if correction['action'] == 'replace':
        check(correction['target'] in routes, 'replacement_route_exists',url)
    else:
        check(correction['recorded_status'] in {404,410}, 'unlink_has_missing_evidence',url)

departed = {path for path, update in member_updates.items() if update.get('membership_state') == 'departed'}
for route in ['/', '/member', '/blog/categories/member-1155238']:
    soup = BeautifulSoup((OUT/routes[route]['file']).read_text(),'html.parser')
    listed = {urlsplit(urljoin('https://preview.invalid'+route+'/',a['href'])).path.rstrip('/') for a in soup.select('.talent-card h3 a')}
    check(not (listed & departed), 'departed_members_not_in_current_roster', route)
    source_members = {urlsplit(a['href']).path for a in next(p for p in pages if p['path']=='/member')['links'] if '/blog/' in a['href']}
    check(listed == (source_members - departed) | {p['path'] for p in roster_additions}, 'current_roster_preserved', route)
    check(len(soup.select('.talent-card')) == len(listed), 'no_duplicate_roster_cards', route)
for path in departed:
    soup = BeautifulSoup((OUT/routes[path]['file']).read_text(),'html.parser')
    check('脱退済み' in soup.select_one('.profile-update').get_text(), 'departure_notice_above_archived_profile', path)
    check('脱退済み' in soup.find('meta',attrs={'name':'description'})['content'], 'departure_in_profile_description', path)

expected_robots_file = 'User-agent: *\n' + ('Allow: /\nSitemap: https://www.pngesports.com/sitemap.xml\n' if args.production else 'Disallow: /\n')
check((OUT/'robots.txt').read_text() == expected_robots_file, 'robots_file_policy', args.production)
check((OUT/'.nojekyll').is_file(), 'jekyll_disabled', '.nojekyll')
sitemap_rows = [element.text for element in ET.parse(OUT/'sitemap.xml').iter('{http://www.sitemaps.org/schemas/sitemap/0.9}loc')]
sitemap_urls = set(sitemap_rows)
check(len(sitemap_rows) == len(sitemap_urls), 'unique_sitemap_urls', len(sitemap_rows))
check(sitemap_urls == {'https://www.pngesports.com' + path.rstrip('/') + '/' for path in routes if path != '/404' and path not in list_aliases}, 'sitemap_routes', len(sitemap_urls))
fallback = BeautifulSoup((OUT/'404.html').read_text(), 'html.parser')
check(fallback.select_one('meta[name="robots"]')['content'] == 'noindex,nofollow', 'fallback_not_indexed', '404.html')
base_path = '/' + args.base_path.strip('/') if args.base_path.strip('/') else ''
for tag in fallback.select('a[href],link[href],script[src],img[src]'):
    value = tag.get('href') or tag.get('src')
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc: continue
    check(parsed.path.startswith(base_path + '/'), 'fallback_hosting_path', value)
    target = OUT / parsed.path[len(base_path):].lstrip('/')
    if target.is_dir(): target /= 'index.html'
    check(target.is_file(), 'fallback_local_target', value)
summary={'source_pages':len(pages),'articles_verified':sum(p['type']=='article' for p in pages),'source_image_references':sum(len(p['images']) for p in pages if p['type']=='article'),'routes':len(routes),'editorial_thumbnails':len(thumbnail_overrides),'thumbnail_designs':len(thumbnail_assets),'production':args.production,'checks':len(checks),'failures':failures,'result':'PASS' if not failures else 'FAIL'}
args.report.parent.mkdir(parents=True, exist_ok=True)
args.report.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
print(json.dumps(summary,ensure_ascii=False,indent=2))
raise SystemExit(bool(failures))
