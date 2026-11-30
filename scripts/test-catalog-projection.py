import unittest,tempfile,sys,importlib.util,json,os,shutil,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'scripts'))
import catalog as c

def load(name,file):
 s=importlib.util.spec_from_file_location(name,ROOT/'scripts'/file);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
f=load('details_fixtures','test-details.py');p=load('projection','catalog-projection.py');pub=load('publication','catalog-publication.py');cl=load('cleanup','cleanup-inbox.py')
class Projection(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.rows=[f.record()];f.fixture(self.root,self.rows);self.site=self.root/'site';self.site.mkdir();self.old=Path.cwd();os.chdir(self.root)
 def tearDown(self):os.chdir(self.old);self.tmp.cleanup()
 def enable(self):
  (self.root/'details-publication.json').write_text(json.dumps(p.CONFIG))
 def test_absent_and_disabled_are_exact_legacy(self):
  self.assertEqual(p.render(self.rows,self.root),c.render(self.rows));self.assertEqual(p.assets(self.rows,self.root),{})
  (self.root/'details-publication.json').write_text(json.dumps({**p.CONFIG,'enabled':False}));self.assertEqual(p.render(self.rows,self.root),c.render(self.rows))
 def test_enabled_strict_projection_not_raw(self):
  self.enable();value=p.render(self.rows,self.root);self.assertNotEqual(value,c.render(self.rows));self.assertIn(b'Depiction: https://mowang-repo.pages.dev/depictions/auto/',value);self.assertEqual(value,c.publication_render(self.rows,self.root))
 def test_reject_unreviewed_config(self):
  for value in [{**p.CONFIG,'base':'https://evil.invalid'}, {**p.CONFIG,'enabled':'true'},{**p.CONFIG,'extra':1}]:
   (self.root/'details-publication.json').write_text(json.dumps(value))
   with self.assertRaises(ValueError):p.render(self.rows,self.root)
 def test_stage_and_verify_every_byte(self):
  self.enable();p.stage(self.rows,self.root,self.site);assets=p.verify(self.rows,self.root,self.site);self.assertEqual(len(assets),7);self.assertIn('depictions/auto/mapping.json',assets)
 def test_reject_tamper_missing_extra(self):
  self.enable();p.stage(self.rows,self.root,self.site);name=self.site/'depictions/auto/detail.js';raw=name.read_bytes();name.write_bytes(raw+b'evil')
  with self.assertRaises(ValueError):p.verify(self.rows,self.root,self.site)
  name.write_bytes(raw);extra=self.site/'depictions/auto/unknown.json';extra.write_text('{}')
  with self.assertRaises(ValueError):p.verify(self.rows,self.root,self.site)
  extra.unlink();name.unlink()
  with self.assertRaises(ValueError):p.verify(self.rows,self.root,self.site)
 def test_reserved_namespace_cannot_be_replaced(self):
  self.enable();(self.site/'depictions/auto').mkdir(parents=True)
  with self.assertRaises(ValueError):p.stage(self.rows,self.root,self.site)
 def test_symlink_assets_rejected(self):
  self.enable();p.stage(self.rows,self.root,self.site);target=self.site/'depictions/auto/detail.css';data=target.read_bytes();target.unlink();external=self.root/'external';external.write_bytes(data);target.symlink_to(external)
  with self.assertRaises(ValueError):p.verify(self.rows,self.root,self.site)
 def test_author_entry_preserved(self):
  self.enable();rows=[f.record(b'Depiction: https://author.invalid/page\n')];self.assertEqual(p.render(rows,self.root),c.render(rows))
 def test_receipt_rejects_raw_index_when_enabled(self):
  self.enable();(self.site/'Packages').write_bytes(c.render(self.rows));(self.site/'Release').write_bytes(b'fixture')
  with self.assertRaisesRegex(ValueError,'exact committed'):pub.receipt(self.rows,'a'*40,self.site,{}, {}, {},'https://example.invalid','1',b'{}')
 def test_receipt_rejects_incomplete_detail_manifest(self):
  self.enable();p.stage(self.rows,self.root,self.site);(self.site/'Packages').write_bytes(p.render(self.rows,self.root));(self.site/'Release').write_bytes(b'fixture')
  with self.assertRaisesRegex(ValueError,'manifest detail coverage'):pub.receipt(self.rows,'a'*40,self.site,{}, {}, {},'https://example.invalid','1',b'{}')
 def test_cleanup_rejects_old_raw_receipt(self):
  self.enable();proof={'schema':1,'success':True,'physical_gc_enabled':False,'catalog_sha256':c.sha(c.encoded(self.rows)),'index_sha256':c.sha(c.render(self.rows)),'records':1}
  with self.assertRaisesRegex(ValueError,'receipt/catalog/index'):cl.candidates(self.rows,{}, {},proof,set())
 def test_real_site_builder_enabled_projection(self):
  self.enable();shutil.copytree(ROOT/'scripts',self.root/'scripts');shutil.copytree(ROOT/'detail-assets',self.root/'detail-assets')
  subprocess.run(['git','init','-q',str(self.root)],check=True)
  subprocess.run(['git','add','.'],cwd=self.root,check=True)
  subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','fixture'],cwd=self.root,check=True)
  # No Deb files or network/credentials: catalog is permanent source.
  env={k:v for k,v in os.environ.items() if not any(x in k.upper() for x in ['TOKEN','SECRET','PASSWORD','COOKIE','ACCESS_KEY','R2_','AWS_','CLOUDFLARE'])};env['R2_PUBLIC_BASE_URL']='https://example.invalid/repo'
  run=subprocess.run(['bash','scripts/update-repository.sh'],cwd=self.root,env=env,capture_output=True)
  self.assertEqual(run.returncode,0,run.stderr.decode(errors='replace'));self.assertEqual((self.root/'_site/Packages').read_bytes(),p.render(self.rows,self.root));self.assertTrue(p.verify(self.rows,self.root,self.root/'_site'))
if __name__=='__main__':unittest.main(verbosity=2)
