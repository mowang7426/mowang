"""One strict deterministic projection for build, publication, receipt and cleanup.
No environment toggle or index-derived fallback; committed config is the gate.
"""
import importlib.util,json,tempfile,hashlib
from pathlib import Path
import catalog as c
CONFIG={'schema':1,'enabled':True,'base':'https://mowang-repo.pages.dev'}

def config(root):
 p=Path(root)/'details-publication.json'
 if not p.exists():return None
 if p.is_symlink():raise ValueError('symlink details configuration')
 v=c.loads(p.read_bytes())
 if v == {**CONFIG,'enabled':False}:return None
 if v != CONFIG:raise ValueError('unreviewed detail projection configuration')
 return v

def builder(root):
 # Import this reviewed implementation, not an arbitrary path from config.
 s=importlib.util.spec_from_file_location('strict_details_builder',Path(__file__).with_name('build-details.py'))
 d=importlib.util.module_from_spec(s);s.loader.exec_module(d);return d

def render(records,root='.'):
 v=config(root)
 if not v:return c.render(records)
 return builder(root).candidate_index(records,v['base'])

def assets(records,root='.'):
 v=config(root)
 if not v:return {}
 d=builder(root)
 # Reuse the same reviewed exporter byte-for-byte, including stats mapping.
 # The record set must be the catalog already selected by the publisher.
 actual,_=c.load_catalog(root)
 if actual != records:raise ValueError('detail source differs from selected catalog')
 with tempfile.TemporaryDirectory(prefix='strict-detail-projection-') as temporary:
  output=Path(temporary)/'export'
  d.generate(root,output,v['base'])
  return {str(p.relative_to(output)):p.read_bytes() for p in output.rglob('*') if p.is_file() and p.name!='detail-build.json'}

def stage(records,root,site):
 site=Path(site);v=config(root)
 if not v:return
 if site.is_symlink() or (site/'depictions').is_symlink():raise ValueError('symlink detail parent')
 target=site/'depictions/auto'
 if target.exists() or target.is_symlink():raise ValueError('reserved generated detail namespace already exists')
 for name,data in assets(records,root).items():
  p=site/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)

def verify(records,root,site):
 expected=assets(records,root);site=Path(site)
 if not expected:return {}
 if site.is_symlink() or any(p.is_symlink() for p in (site/'depictions',site/'depictions/auto')):raise ValueError('symlink detail parent')
 actual={str(p.relative_to(site)):p for p in (site/'depictions/auto').rglob('*') if p.is_file()}
 if set(actual)!=set(expected):raise ValueError('detail assets missing or unapproved extra files')
 for name,data in expected.items():
  if actual[name].is_symlink() or actual[name].read_bytes()!=data:raise ValueError('detail assets differ from deterministic committed projection: '+name)
 return {name:{'sha256':c.sha(data),'size':len(data)} for name,data in expected.items()}
