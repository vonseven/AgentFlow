"""仅在总控的临时试件中检查阶段控制，隔离于三个正式目录。"""
from pathlib import Path
import json,sys,subprocess as sp,os,shutil,tempfile,hashlib,secrets,datetime
M=Path(__file__).resolve().parent
ROOT=M.parent/'产品工作框架-底座 - 剧本2'
assert (ROOT/'projects/青屿仓配').exists()==False
tmp=Path(tempfile.mkdtemp(prefix='控制验证-',dir=M/'启动前检查'))
A=tmp/'审查';V=A/'剧本2';V.mkdir(parents=True)
R=tmp/ROOT.name
P=R/'_ai_workspace/推演包'
def write(p,s):
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(s,encoding='utf8')
def obj(p):return json.loads(p.read_text(encoding='utf8'))
def put(p,d):write(p,json.dumps(d,ensure_ascii=False))
def sha(f):return hashlib.sha256(f.read_bytes()).hexdigest()
def run(args,cwd,expected=0,find=''):
    q=sp.run(args,capture_output=True,cwd=cwd,timeout=100)
    msg=(q.stdout+q.stderr).decode('utf-8','replace').strip()
    with (tmp/'预检日志.txt').open('a',encoding='utf-8') as log:log.write(' '.join(str(t) for t in args)[-140:]+'  -> '+str(q.returncode)+'\n'+msg+'\n')
    if expected!=q.returncode or find not in msg:raise ValueError(str(args)[-130:]+msg[:1300])
    if expected!=0:print('正确阻止',find,flush=True)
    return msg
print(tmp,flush=True)
run(['git','clone','-q','--no-hardlinks','--single-branch',ROOT,R],tmp)
for name in obj(M/'底座原始基准.json')['files']:shutil.copyfile(ROOT/name,R/name)
def git(*args):return run(['git',*args],R)
for k,v in [('user.name','QA'),('user.email','qa@example.invalid'),('remote.origin.pushurl','disabled://local-rehearsal')]:git('config','--local',k,v)
git('add','--renormalize','.')
git('diff','--cached','--quiet')
run([sys.executable,'-B','-m','venv','--without-pip','.venv'],R)
write(R/'.venv/Lib/site-packages/deps.pth',str(ROOT/'.venv/Lib/site-packages')+'\n')
shutil.copytree(ROOT/'_ai_workspace/推演包',P)
for k in ['06-推演检查.py','独立审计.py']:shutil.copyfile(M/k,A/k)
cfg=obj(P/'配置.json');cfg['gates']=[1,2,3]
cards=[dict(id='E%02d'%n,request='仅供隔离试件',mode='快速' if n==1 else '完整',decision=False,touch='DHXR' if n==0 else 'DR') for n in range(4)]
put(P/'首批事件.json',dict(cards=cards[:2]))
cfg['tickets']=[]
for i in range(1,4):
    pack=dict(nonce=secrets.token_hex(32),cards=cards[i+1:i+2])
    cfg['tickets'].append(hashlib.sha256(json.dumps(pack,ensure_ascii=False,sort_keys=True).encode()).hexdigest());put(V/('后续%d.json'%i),pack)
for f in (P,V):put(f/'配置.json',cfg)
lock=obj(P/'文件指纹.json')
for name in ['配置.json','首批事件.json']:lock['_ai_workspace/推演包/'+name]=sha(P/name)
for f in (P,V):put(f/'文件指纹.json',lock)
def cli(*a,err=''):return run([R/'.venv/Scripts/python.exe','-B','-X','utf8',P/'06-推演检查.py',*a],R,int(bool(err)),err)
def audit(*a,err=''):return run([sys.executable,'-B','-X','utf8',A/'独立审计.py','2',*a],A,int(bool(err)),err)
def fill(p,t):write(p,p.read_text(encoding='utf8').replace('〔填写〕',t))
def append(p,s):
    with p.open('a',encoding='utf-8') as stream:stream.write(s+'\n')
cli('状态');cli('开轮','E02',err='仅允许当前轮');audit('放行',err='未到节点')
j=R/'projects/青屿仓配';d=j/'deliverables'
for n in range(4):
    e='E%02d'%n
    cli('开轮',e)
    if not n:cli('收轮',e,err='先执行')
    b=P/'事件记录'/e;w=obj(P/'过程证据'/e/'开轮.json')
    ch=j/'changes'/w['work'];inp=j/'inbox'/w['day']
    if n>=2:write(inp/(e+'-资料.md'),'# 虚构试件 '+e+'\n\n只检查封存顺序和文件差分。\n')
    fill(b/'计划.md','试件 '+e+' 必须能打开已有看板并封存')
    cli('解析',e)
    if not n:
        for f in (P/'起始材料').iterdir():shutil.copyfile(f,d/f.name)
        cli('校验',e,err='缺少正式文件')
    else:append(d/'库存需求.md','\n'+e+' 试件补充说明。')
    write(d/'市场部本轮修改说明.md','# 仓配范围说明\n\n仅供入口验证的文档。确认本轮界面可查看全部记录与低库存预警。'+e+'\n')
    for file in ['PROJECT.md','ARTIFACT_INDEX.md','CHANGELOG.md']:append(j/file,e+' 路径核对')
    write(ch/(e+'-差异.md'),'# '+e+' 试件\n\n初始样本的预警名单应含两条记录。专项验证仅检查临时仓库的执行证据和阶段顺序。其他数据使用虚构材料，保留原件并核验初始界面和切换行为。')
    cli('校验',e)
    fill(b/'复盘.md','独立验证用例，文件与运行日志见本轮目录。'+e)
    append(P/'问题台账.md','| '+e+' | 试件 | 验证顺序、送审和放行 | 校验截图 | 核对顺序与证据有效性 |')
    git('add','--','projects/青屿仓配');git('commit','-q','-m','[青屿仓配] '+e+' 独立验证')
    cli('收轮',e);print('临时试件通过',e,flush=True)
    if n==0:continue
    cli('开轮','E%02d'%(n+1),err='禁止开轮')
    if n==3:
        cli('送审',err='据实填写')
        fill(P/'推演总结.md','仅为控制程序预检，不计入正式推演。')
    cli('送审');audit('检查')
    g='G%d'%n
    rev=V/(g+'-审核意见.md');shutil.copyfile(M/'剧本2'/rev.name,rev)
    commit=git('rev-parse','HEAD')
    if n==1:audit('放行','--gate',g,'--commit',commit,err='据实填写')
    text=rev.read_text(encoding='utf8').replace('审查提交：〔填写〕','审查提交：'+commit).replace('审核结论：〔填写〕','审核结论：同意放行').replace('〔填写〕','仅限临时程序自测，核对提交 '+commit[:10]+' '+git('rev-parse','HEAD^')[:10])
    write(rev,text)
    audit('放行','--gate',g,'--commit',commit);cli('状态')
    print('临时试件审核路径通过',g,flush=True)
audit('检查')
append(b/'复盘.md','模拟封存后改写')
cli('状态',err='证据 不符')
print('PASS',flush=True)

