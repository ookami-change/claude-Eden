#!/usr/bin/env python3
"""Optional vendor packages inside the guest; no credentials or account operations."""
from pathlib import Path
import json, os, subprocess, time

PROXY='http://127.0.0.1:18791'
LOG=Path('/var/log/workspace-suite-install.log')
STATUS=Path('/var/lib/workspace-suite-install.json')
env=os.environ.copy()
env['DEBIAN_FRONTEND']='noninteractive'
for name in ['http_proxy','https_proxy','HTTP_PROXY','HTTPS_PROXY']:
    env[name]=PROXY
for name in ['NO_PROXY','no_proxy']:env[name]='localhost,127.0.0.1,::1'

def run(argv, timeout=600):
    with LOG.open('a') as log:
        log.write('\nRUN '+repr(argv)+'\n');log.flush()
        result=subprocess.run(argv,env=env,stdout=log,stderr=log,timeout=timeout)
    if result.returncode:raise RuntimeError('Command failed: '+repr(argv)+'; see '+str(LOG))

def key(url, name, expected):
    p=Path('/etc/apt/keyrings')/name;p.parent.mkdir(parents=True,exist_ok=True)
    run(['/usr/bin/curl','-fSsL','--retry','3','--max-time','60','--proxy',PROXY,'--noproxy','','-o',str(p),url],180)
    value=subprocess.check_output(['/usr/bin/gpg','--batch','--show-keys','--with-colons',str(p)],text=True)
    fingerprints=[line.split(':')[9] for line in value.splitlines() if line.startswith('fpr:')]
    if expected not in fingerprints:raise RuntimeError('Repository key fingerprint mismatch: '+name)
    p.chmod(0o644)
    return str(p)

report={'started_at':time.time(),'phase':'repository_keys','passed':False}
try:
    google=key('https://dl.google.com/linux/linux_signing_key.pub','workspace-browser.asc','EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796')
    desktop=key('https://downloads.claude.ai/claude-desktop/key.asc','workspace-desktop.asc','31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE')
    cli=key('https://downloads.claude.ai/keys/claude-code.asc','workspace-code.asc','31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE')
    sources={'workspace-browser.list':f'deb [arch=arm64 signed-by={google}] https://dl.google.com/linux/chrome/deb/ stable main\n',
             'workspace-desktop.list':f'deb [arch=arm64 signed-by={desktop}] https://downloads.claude.ai/claude-desktop/apt/stable stable main\n',
             'workspace-code.list':f'deb [arch=arm64 signed-by={cli}] https://downloads.claude.ai/claude-code/apt/stable stable main\n'}
    for name,text in sources.items():
        p=Path('/etc/apt/sources.list.d')/name;p.write_text(text);p.chmod(0o644)
    report['phase']='apt_update';STATUS.write_text(json.dumps(report))
    run(['/usr/bin/apt-get','-o','APT::Update::Error-Mode=any','-o','Acquire::https::Timeout=30','update'])
    report['phase']='install';STATUS.write_text(json.dumps(report))
    run(['/usr/bin/apt-get','-y','--no-install-recommends','install','google-chrome-stable','claude-desktop','claude-code'],1100)
    report['packages']=subprocess.check_output(['/usr/bin/dpkg-query','-W','-f=${Package}\t${Version}\t${Architecture}\n','google-chrome-stable','claude-desktop','claude-code'],text=True)
    report['phase']='installed';report['passed']=True
except Exception as exc:
    report['error']=str(exc)
finally:
    report['finished_at']=time.time();STATUS.write_text(json.dumps(report,indent=2))
print(json.dumps(report,indent=2))
if not report['passed']:raise SystemExit(1)
