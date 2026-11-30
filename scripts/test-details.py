#!/usr/bin/env python3
"""No network, credentials, Git writes or publication. Real catalog fixture tests."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import catalog as c
spec=importlib.util.spec_from_file_location('details',Path(__file__).with_name('build-details.py'))
d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)


def record(extra=b'', package=b'org.test.real', version=b'1.0', arch=b'iphoneos-arm64', sha=b'a'*64, blob='b'*40):
    raw=b'Package: '+package+b'\nVersion: '+version+b'\nArchitecture: '+arch+b'\nSize: 123\nSHA256: '+sha+b'\nFilename: debs/original.deb\n'+extra
    return c.make_record(raw.rstrip(b'\n'),blob)


def fixture(root, records):
    (root/'packages').mkdir();(root/'catalog-state').mkdir()
    ledger={'schema':1,'processed':{}}
    for r in records:
        (root/'packages'/(r['id']+'.json')).write_bytes(c.encoded(r))
        ledger['processed'][c.source_token(r['source'])]=c.ledger_row(r)
    (root/'catalog-state/processed.json').write_bytes(c.encoded(ledger))


def digest_tree(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


class Details(unittest.TestCase):
    def test_missing_is_explicit_no_example_numbers(self):
        page=d.render_html(record(),d.DEFAULT_BASE)
        for text in ['未提供作者','未提供描述','未提供中文介绍','未提供更新日志','未提供系统版本依赖','未提供截图','尚未加载真实统计']:
            self.assertIn(text,page)
        for text in ['半透悬浮底栏','泽哥有道理','模拟一次下载','>48<','>31<','>8<','iOS 15.0+']:
            self.assertNotIn(text,page)
        self.assertIn('iphoneos-arm64',page)

    def test_multiline_display_only(self):
        r=record(b'Description: English summary\n More details\n .\n Another paragraph\n')
        original=r['metadata_b64'];f=d.metadata(r)
        self.assertEqual(f['description'],'English summary\nMore details\n\nAnother paragraph')
        self.assertEqual(r['metadata_b64'],original)

    def test_nonutf8_historical_bytes_not_mutated(self):
        r=record(b'Description: legacy \xff\n');raw=c.unb64(r['metadata_b64'])
        self.assertIn('\ufffd',d.metadata(r)['description'])
        self.assertIn(b'legacy \xff',d.candidate_index([r],d.DEFAULT_BASE))
        self.assertEqual(c.unb64(r['metadata_b64']),raw)

    def test_html_injection_is_escaped(self):
        r=record(b'Name: <script>alert(1)</script>\nDescription: </p><script>alert(2)</script>\nAuthor: " onmouseover="alert(3)\n')
        page=d.render_html(r,d.DEFAULT_BASE)
        self.assertNotIn('<script>alert(',page)
        self.assertIn('&lt;script&gt;',page)
        self.assertNotIn('onmouseover="alert(3)',page)

    def test_author_link_preserved_and_not_superseded(self):
        extra=b'Depiction: https://author.invalid/detail\nDescription: text\n'
        r=record(extra);result=d.candidate_index([r],d.DEFAULT_BASE)
        self.assertIn(b'Depiction: https://author.invalid/detail',result)
        self.assertNotIn(b'SileoDepiction:',result)
        self.assertIn('作者原始详情',d.render_html(r,d.DEFAULT_BASE))

    def test_sileo_only_not_superseded(self):
        r=record(b'SileoDepiction: https://author.invalid/sileo.json\n')
        raw=d.candidate_index([r],d.DEFAULT_BASE)
        self.assertEqual(raw.count(b'SileoDepiction:'),1)
        self.assertNotIn(b'\nDepiction:',raw)

    def test_unsafe_author_url_remains_in_candidate_but_not_active_html(self):
        r=record(b'Depiction: javascript:alert(1)\n')
        self.assertIn(b'Depiction: javascript:alert(1)',d.candidate_index([r],d.DEFAULT_BASE))
        self.assertNotIn('href="javascript:',d.render_html(r,d.DEFAULT_BASE))
        self.assertIn('不是安全 HTTP(S)',d.render_html(r,d.DEFAULT_BASE))

    def test_missing_links_added_to_candidate_only(self):
        r=record();raw=c.unb64(r['metadata_b64']);result=d.candidate_index([r],d.DEFAULT_BASE)
        self.assertIn(b'\nDepiction: https://mowang-repo.pages.dev/depictions/auto/',result)
        self.assertIn(b'\nSileoDepiction: https://mowang-repo.pages.dev/depictions/auto/',result)
        self.assertEqual(c.unb64(r['metadata_b64']),raw)
        self.assertEqual(result.count(b'Depiction:'),2)
        self.assertEqual(len(c.paragraphs(result)),1)

    def test_empty_links_no_duplicates(self):
        r=record(b'Depiction: \nSileoDepiction: \n')
        result=d.candidate_index([r],d.DEFAULT_BASE)
        self.assertEqual(result.count(b'\nDepiction:'),1);self.assertEqual(result.count(b'\nSileoDepiction:'),1)
        c.paragraphs(result)

    def test_existing_metadata_bytes_preserved(self):
        r=record('Description: 中文\n Continuation\nDepiction: https://author.invalid/\n'.encode())
        expected=c.unb64(r['metadata_b64']).replace(b'Filename: debs/original.deb',b'Filename: '+r['object_key'].encode())+b'\n\n'
        self.assertEqual(d.candidate_index([r],d.DEFAULT_BASE),expected)

    def test_system_depends_not_inferred_from_arch(self):
        r=record(b'Depends: firmware (>= 16.0), mobilesubstrate\n')
        page=d.render_html(r,d.DEFAULT_BASE)
        self.assertIn('firmware (&gt;= 16.0), mobilesubstrate',page)
        self.assertNotIn('iOS 15',page)

    def test_real_changelog_shown_not_fabricated(self):
        r=record(b'Changelog: fixed issue 7\n more from author\n')
        self.assertIn('fixed issue 7\nmore from author',d.render_html(r,d.DEFAULT_BASE))

    def test_sileo_schema_has_real_fields_and_no_fake_counts(self):
        r=record(b'Description: Real description\n')
        value=d.sileo(r)
        self.assertEqual(value['class'],'DepictionTabView')
        views=value['tabs'][0]['views']
        self.assertEqual([v['class'] for v in views],['DepictionHeaderView','DepictionMarkdownView','DepictionTableTextView','DepictionTableTextView','DepictionHeaderView','DepictionLabelView','DepictionHeaderView','DepictionLabelView','DepictionButtonView'])
        self.assertIn('Real description',views[1]['markdown'])
        self.assertIn('未提供更新日志',views[5]['text'])
        self.assertNotIn('stats',json.dumps(value))
        self.assertEqual(views[-1],{'class':'DepictionButtonView','text':'查看网页与实时统计 ↗','action':d.DEFAULT_BASE+d.detail_path(r),'openExternal':True})

    def test_author_entry_generated_json_remains_legacy_bytes(self):
        r=record(b'Description: old\nDepiction: https://author.invalid/page\nHomepage: javascript:alert(1)\n')
        views=d.sileo(r)['tabs'][0]['views']
        self.assertEqual(views[0],{'class':'DepictionSubheaderView','title':'org.test.real'})
        self.assertEqual(views[-1],{'class':'DepictionButtonView','title':'作者原始入口：depiction','action':'https://author.invalid/page'})
        self.assertFalse(any(v.get('action','').startswith('javascript:') for v in views))

    def test_special_long_markdown_is_plain_not_links_or_html(self):
        injection=b'Name: [open](javascript:alert(1)) <img src=x onerror=alert(2)>\nDescription: https://evil.invalid/ ![x](https://evil.invalid/p.png) <script>alert(3)</script>\n '+b'*'*12000+b'\n'
        r=record(injection)
        views=d.sileo(r)['tabs'][0]['views']
        md=views[1]['markdown']
        self.assertIn('\\[open\\]\\(javascript:',md)
        self.assertIn('&lt;img',md)
        self.assertNotIn('<script>',md)
        self.assertNotIn('![x](',md)
        self.assertGreater(len(md),12000)
        self.assertEqual([v['action'] for v in views if 'action' in v],[d.DEFAULT_BASE+d.detail_path(r)])

    def test_repeated_package_version_architecture_still_distinct_actions(self):
        a=record(blob='b'*40);b=record(blob='c'*40)
        self.assertNotEqual(a['id'],b['id'])
        for r in [a,b]:
            views=d.sileo(r,'https://review.invalid/path/')['tabs'][0]['views']
            self.assertEqual(views[-1]['action'],'https://review.invalid/path/'+d.detail_path(r))
            self.assertEqual(views[2]['text'],'1.0 / iphoneos-arm64')
        self.assertNotEqual(d.sileo(a)['tabs'][0]['views'][-1]['action'],d.sileo(b)['tabs'][0]['views'][-1]['action'])

    def test_generation_immutable_deterministic_and_shared_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);root=p/'repo';root.mkdir()
            # Two records reference one physical SHA: never duplicate package counts.
            rows=[record(version=b'1'),record(version=b'2',blob='c'*40)]
            fixture(root,rows);before=digest_tree(root)
            a=p/'one';b=p/'two';d.generate(root,a);d.generate(root,b)
            self.assertEqual(digest_tree(a),digest_tree(b));self.assertEqual(digest_tree(root),before)
            mapping=json.loads((a/'depictions/auto/packages'/ (d.package_key('org.test.real')+'.json')).read_text())
            self.assertEqual(mapping['objects'],['a'*64]);self.assertEqual(len(mapping['records']),2)
            self.assertEqual(len(list(a.glob('depictions/auto/*/index.html'))),2)

    def test_export_cannot_overlap_or_overwrite_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'repo';root.mkdir();fixture(root,[record()]);before=digest_tree(root)
            for dest in [root,root/'out',root.parent]:
                with self.assertRaises(ValueError):d.generate(root,dest)
            out=Path(tmp)/'out';out.mkdir()
            with self.assertRaises(ValueError):d.generate(root,out)
            with self.assertRaises(ValueError):d.generate(root,Path(tmp)/'safe',candidate=root/'Packages')
            self.assertEqual(digest_tree(root),before)

    def test_invalid_catalog_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'repo';root.mkdir();fixture(root,[record()])
            f=next((root/'packages').glob('*.json'));value=json.loads(f.read_text());value['sha256']='f'*64;f.write_text(json.dumps(value))
            with self.assertRaises(ValueError):d.generate(root,Path(tmp)/'out')

    def test_bad_base_urls_rejected(self):
        for value in ['http://example.com/','https://user:pass@example.com/','https://example.com/?x=y','https://example.com/#fragment','javascript:alert(1)']:
            with self.assertRaises(ValueError):d.base_url(value)

    def test_safe_link_controls_credentials_rejected(self):
        for link in ['javascript:alert(1)','data:text/html,bad','https://user:pass@host/','https://host/\nX:bad']:
            self.assertEqual(d.safe_link(link),'')

    def test_package_key_does_not_merge_lossy_nonutf8_names(self):
        self.assertNotEqual(d.package_key('a\udcff'),d.package_key('a\ufffd'))

if __name__=='__main__':unittest.main(verbosity=2)
