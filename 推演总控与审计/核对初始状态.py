from pathlib import Path
import hashlib,json,datetime,subprocess as sp,sys,os
M=Path(__file__).resolve().parent
def get(p):return json.loads(p.read_text(encoding='utf8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def run(r,args,code=0):
    q=sp.run(args,cwd=r,capture_output=True,timeout=120)
    s=(q.stdout+q.stderr).decode('utf8','replace').strip()
    assert q.returncode==code,(s,q.returncode)
    return s
def git(r,*a):return run(r,['git','--no-optional-locks',*a])
base=M.parent/'产品工作框架-底座';ref=get(M/'底座原始基准.json')
assert all(sha(base/k)==h for k,h in ref['files'].items())
assert not git(base,'status','--porcelain')
rows=[];roots=[]
for i in (1,2,3):
    v=M/('剧本%d'%i);cfg=get(v/'配置.json');r=M.parent/cfg['root'];p=r/'_ai_workspace/推演包';py=r/'.venv/Scripts/python.exe'
    assert sha(M/'06-推演检查.py')==sha(p/'06-推演检查.py')
    assert git(r,'rev-parse','HEAD')==ref['commit'] and not git(r,'status','--porcelain')
    assert Path(git(r,'rev-parse','--absolute-git-dir'))==r/'.git'
    assert git(r,'config','--local','push.default')=='nothing' and git(r,'config','--local','remote.origin.pushurl')=='disabled://local-rehearsal'
    assert all(not list((p/f).iterdir()) for f in ['过程证据','事件记录','审核回执'])
    assert set(x.name for x in (r/'projects').iterdir())=={'.gitkeep','文件输入输出放置规范.md'}
    assert not (v/'已签发').exists() or not list((v/'已签发').iterdir())
    assert all(not (p/k).exists() for k in ['后续1.json','独立验收对照.md','重放事件.json'])
    cards=get(p/'首批事件.json')['cards']
    assert len(cards)==cfg['gates'][0]+1
    for level in [1,2,3]:
        w=get(v/('后续%d.json'%level))
        assert hashlib.sha256(json.dumps(w,ensure_ascii=False,sort_keys=True).encode()).hexdigest()==cfg['tickets'][level-1]
        cards.extend(w['cards']);assert len(cards)==cfg['gates'][min(level,2)]+1
    assert cards==get(v/'重放事件.json')
    assert [c['id'] for c in cards]==['E%02d'%n for n in range(len(cards))]
    assert all(set(c['touch'])<=set(cfg['files']) and len(c['touch'])>=2 for c in cards)
    assert len(set(c['request'] for c in cards))==len(cards)
    cli=[py,'-B','-X','utf8',p/'06-推演检查.py']
    s=run(r,cli+['状态']);print(s,flush=True);assert '可开轮 E00' in s
    x=run(M,[sys.executable,'-B','-X','utf8',M/'独立审计.py',str(i),'检查'])
    assert '尚无可放行的节点' in x
    prep=M/'启动前检查'/str(i)
    assert all(z in (prep/'离线原型验收.log').read_text(encoding='utf8') for z in ['exit=0','fail=0','warn=0'])
    assert len(list((prep/'parsed').glob('*.md')))==len(list((p/'起始材料').iterdir()))
    for f in (p/'起始材料').iterdir():
        assert sha(f) in (prep/'parsed'/(f.name+'.md')).read_text(encoding='utf8')
    roots.append(str(r))
    rows.append(dict(case=i,title=cfg['project'],gates=cfg['gates'],n=len(cards)-1,frozen=len(get(v/'文件指纹.json')),git=ref['commit'],root=str(r),python=str(py),status=s,master=x))
assert len(set(roots))==3
stamp=datetime.datetime.now().astimezone().isoformat(timespec='seconds')
(M/'启动前检查'/'正式状态.json').write_text(json.dumps(dict(verified=stamp,entries=rows),ensure_ascii=False,indent=2),encoding='utf8')
print('PASS',stamp,'total',sum(r['n'] for r in rows))

