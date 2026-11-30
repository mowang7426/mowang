#!/usr/bin/env python3
"""Offline, deterministic detail export. Never writes catalog, ledger, DEBs or R2.

Candidate Packages is an explicit review artifact, NOT an input accepted by the
existing production publisher (which still enforces exact catalog rendering).
"""
import argparse
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit
import catalog as c

ASSETS = Path(__file__).resolve().parents[1] / 'detail-assets'
DEFAULT_BASE = 'https://mowang-repo.pages.dev/'


def base_url(value):
    u = urlsplit(value)
    if any(x.isspace() or ord(x) < 32 or ord(x) == 127 or x in '<>"\\\\' for x in value) or u.scheme != 'https' or not u.netloc or u.username or u.password or u.query or u.fragment:
        raise ValueError('detail base must be an absolute HTTPS URL without credentials/query/fragment')
    return value.rstrip('/') + '/'


def safe_link(value):
    if any(ord(x) < 32 or ord(x) == 127 for x in value):
        return ''
    try:
        u = urlsplit(value)
        return value if u.scheme in ('https', 'http') and u.netloc and not u.username and not u.password else ''
    except ValueError:
        return ''


def metadata(record):
    raw = c.unb64(record['metadata_b64'])
    c.fields(raw)
    # Catalog may contain non-UTF8 historical bytes: replacement is DISPLAY ONLY.
    # The original metadata_b64 and candidate index bytes are never decoded/re-encoded.
    result = {}; previous = None
    for line in raw.split(b'\n'):
        if line.startswith((b' ', b'\t')):
            text = line[1:]
            result[previous] += '\n' + ('' if text == b'.' else text.decode('utf-8', 'replace'))
        else:
            key, value = line.split(b': ', 1)
            previous = key.decode('ascii').lower()
            result[previous] = value.decode('utf-8', 'replace')
    return result


def package_key(package):
    # Hash original identity bytes, not a lossy display name; stable and URL-safe.
    return hashlib.sha256(package.encode('utf-8', 'surrogateescape')).hexdigest()


def detail_path(record):
    return 'depictions/auto/' + record['id'] + '/index.html'


def candidate_index(records, base):
    base = base_url(base)
    out = []
    for r in records:
        raw = re.sub(rb'^Filename: [^\n]*', b'Filename: ' + r['object_key'].encode(), c.unb64(r['metadata_b64']), flags=re.M)
        f = metadata(r)
        # SileoDepiction would supersede the author's HTML. If either original
        # entry exists, keep both fields exactly as-is and only offer side links.
        if not f.get('depiction') and not f.get('sileodepiction'):
            stem = base + detail_path(r).removesuffix('index.html')
            # Remove empty fields before appending to avoid duplicate Deb fields.
            raw = re.sub(rb'^(?:Depiction|SileoDepiction):[^\n]*(?:\n[ \t][^\n]*)*\n?', b'', raw, flags=re.M | re.I).rstrip(b'\n')
            raw += b'\nDepiction: ' + (stem + 'index.html').encode() + b'\nSileoDepiction: ' + (stem + 'sileo.json').encode()
        out.append(raw)
    return b'\n\n'.join(out) + b'\n\n'


def render_html(record, base):
    f = metadata(record)
    e = lambda value: html.escape(str(value), quote=True)
    missing = '未提供'
    title = f.get('name') or f['package']
    description = f.get('description') or 'Catalog 未提供描述。'
    chinese_note = '' if re.search('[\u3400-\u9fff]', f.get('description', '')) else '<p class="notice">未提供中文介绍；已有描述仅展示 catalog 原文，未自动翻译。</p>'
    log = f.get('changelog') or f.get('changes') or '未提供更新日志。版本号不代表已提供变更内容。'
    firmware = f.get('depends', '')
    firmware = firmware if re.search(r'(^|[,| ])firmware\b', firmware) else '未提供系统版本依赖；不据架构推测系统支持范围。'
    links = []
    for key, label in [('depiction', '作者原始详情'), ('sileodepiction', '作者 Sileo 详情'), ('homepage', '作者主页')]:
        if f.get(key):
            value = safe_link(f[key])
            links.append('<a target="_blank" rel="noopener noreferrer" href="'+e(value)+'">'+label+' ↗</a>' if value else '<span>'+label+'：原字段不是安全 HTTP(S) 链接，未启用。</span>')
    info = [('包 ID', f['package']), ('作者', f.get('author', missing)), ('维护者', f.get('maintainer', missing)), ('版本', f['version']), ('适用架构（原字段）', f['architecture']), ('系统依赖（原字段）', firmware), ('全部依赖（原字段）', f.get('depends', missing)), ('分类', f.get('section', missing)), ('包大小', str(record['size'])+' bytes'), ('SHA256', record['sha256'])]
    rows = ''.join('<div class="row"><dt>'+e(k)+'</dt><dd>'+e(v)+'</dd></div>' for k,v in info)
    template = (ASSETS/'template.html').read_text()
    substitutions = {'TITLE':e(title),'AUTHOR':e(f.get('author','未提供作者')),'VERSION':e(f['version']),'ARCH':e(f['architecture']),'SIZE':e(str(record['size'])+' bytes'),'DESCRIPTION':e(description),'CHINESE_NOTE':chinese_note,'CHANGELOG':e(log),'ROWS':rows,'LINKS':'<br>'.join(links) or '<span>未提供作者详情入口。</span>','DOWNLOAD':e(base+record['object_key']),'SHA':e(record['sha256']),'PACKAGE_KEY':package_key(record['identity']['package']),'RECORD':e(record['id'])}
    return re.sub(r'\{\{([A-Z_]+)\}\}',lambda m:substitutions[m[1]],template)


def markdown_plain(value):
    """Escape catalog text as Markdown *text*, never markup or active links."""
    value = str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    return re.sub(r'([\\`*_{}\[\]()#+.!|~-])', r'\\\1', value)


def sileo(record, base=DEFAULT_BASE):
    f = metadata(record)
    # Original author entry takes precedence. Keep even its generated (unused)
    # JSON byte-for-byte stable; only automatic depictions get the new layout.
    if f.get('depiction') or f.get('sileodepiction'):
        views=[{'class':'DepictionSubheaderView','title':f.get('name') or f['package']}, {'class':'DepictionLabelView','text':f.get('description') or '未提供描述','numberOfLines':0}, {'class':'DepictionLabelView','text':'版本 '+f['version']+' · 架构 '+f['architecture'],'numberOfLines':0}, {'class':'DepictionLabelView','text':f.get('changelog') or f.get('changes') or '未提供更新日志','numberOfLines':0}]
        for field in ['depiction','sileodepiction','homepage']:
            link=safe_link(f.get(field,''))
            if link: views.append({'class':'DepictionButtonView','title':'作者原始入口：'+field,'action':link})
        return {'class':'DepictionTabView','tintColor':'#7060E8','tabs':[{'class':'DepictionStackView','tabname':'详情','views':views}]}

    base = base_url(base)
    title = f.get('name') or f['package']
    description = f.get('description') or 'Catalog 未提供描述。'
    log = f.get('changelog') or f.get('changes') or 'Catalog 未提供更新日志；不根据版本号推断变更。'
    views = [
        {'class':'DepictionHeaderView','title':'关于此插件'},
        {'class':'DepictionMarkdownView','markdown':'### '+markdown_plain(title)+'\n\n'+markdown_plain(description),'useSpacing':True},
        {'class':'DepictionTableTextView','title':'版本 / 架构','text':f['version']+' / '+f['architecture']},
        {'class':'DepictionTableTextView','title':'包标识','text':f['package']},
        {'class':'DepictionHeaderView','title':'更新日志'},
        {'class':'DepictionLabelView','text':log,'numberOfLines':0},
        {'class':'DepictionHeaderView','title':'下载请求统计'},
        {'class':'DepictionLabelView','text':'原生 JSON 不显示实时数字。点击下方按钮访问现有 HTML 统计页；下载请求计数不等于安装数，且可能缓存。','numberOfLines':0},
        {'class':'DepictionButtonView','text':'查看网页与实时统计 ↗','action':base+detail_path(record),'openExternal':True},
    ]
    return {'class':'DepictionTabView','tintColor':'#7060E8','tabs':[{'class':'DepictionStackView','tabname':'详情','views':views}]}


def generate(root, output, base=DEFAULT_BASE, candidate=None):
    root=Path(root).resolve(); output=Path(output).resolve(); base=base_url(base)
    # No output may overlap source-of-truth or an existing output directory.
    # A fresh destination avoids silent deletion/stale generated pages on unlist.
    if output==root or root in output.parents or output in root.parents:
        raise ValueError('export must be in a fresh directory outside the repository')
    if output.exists(): raise ValueError('output exists; use a new export directory')
    if candidate and (Path(candidate).resolve()==root or root in Path(candidate).resolve().parents):
        raise ValueError('candidate index must be outside the repository')
    records,ledger=c.load_catalog(root)
    output.mkdir(parents=True)
    auto=output/'depictions/auto';auto.mkdir(parents=True)
    for asset in ['detail.css','detail.js']:shutil.copyfile(ASSETS/asset,auto/asset)
    packages={}; mapping={}
    for r in records:
        f=metadata(r); dest=output/detail_path(r); dest.parent.mkdir(parents=True)
        dest.write_text(render_html(r,base),encoding='utf-8')
        (dest.parent/'sileo.json').write_bytes(c.encoded(sileo(r,base)))
        key=package_key(r['identity']['package'])
        entry={'record':r['id'],'package':f['package'],'version':f['version'],'architecture':f['architecture'],'sha256':r['sha256'],'detail':detail_path(r)}
        packages.setdefault(key,{'schema':1,'package':f['package'],'objects':[],'records':[]})
        packages[key]['objects'].append(r['sha256']);packages[key]['records'].append(entry)
        mapping[r['id']]=entry
    (auto/'packages').mkdir()
    for key,value in packages.items():
        value['objects']=sorted(set(value['objects']))
        (auto/'packages'/(key+'.json')).write_bytes(c.encoded(value))
    (auto/'mapping.json').write_bytes(c.encoded({'schema':1,'records':mapping}))
    index='<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>莫忘自动详情目录</title><h1>莫忘自动详情 · Catalog 原文</h1><ul>'+''.join('<li><a href="'+html.escape(r['id'],quote=True)+'/index.html">'+html.escape(metadata(r).get('name') or metadata(r)['package'])+' · '+html.escape(metadata(r)['version'])+' · '+html.escape(metadata(r)['architecture'])+'</a></li>' for r in records)+'</ul></html>'
    (auto/'index.html').write_text(index)
    if candidate:
        candidate=Path(candidate)
        if candidate.exists():raise ValueError('candidate index exists; will not overwrite')
        candidate.parent.mkdir(parents=True,exist_ok=True);candidate.write_bytes(candidate_index(records,base))
    report={'schema':1,'records':len(records),'objects':len({r['sha256'] for r in records}),'packages':len(packages),'index_policy':'preserve either author entry; only add when both absent','source_catalog_sha256':c.sha(c.encoded(records)),'production_integration':False,'candidate_index':str(candidate) if candidate else None}
    (output/'detail-build.json').write_bytes(c.encoded(report));return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',default='.');p.add_argument('--output',required=True);p.add_argument('--base',default=DEFAULT_BASE);p.add_argument('--candidate-index');a=p.parse_args()
    print(json.dumps(generate(a.root,a.output,a.base,a.candidate_index),sort_keys=True))
if __name__=='__main__':main()
