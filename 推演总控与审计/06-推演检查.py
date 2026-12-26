"""本地推演的证据收集与阶段检查。仅调用原版工具，业务结论留给独立审查。"""
from pathlib import Path
import os,sys,json,re,subprocess,datetime,hashlib,shutil,zipfile
sys.dont_write_bytecode=True
for stream in (sys.stdout,sys.stderr):
    if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8',errors='replace')
class Stop(Exception):pass
def need(x,s):
    if not x:raise Stop(s)
def now():return datetime.datetime.now().astimezone().isoformat(timespec='seconds')
def read(p):return p.read_text(encoding='utf-8-sig')
def obj(p):return json.loads(read(p))
def save(p,s):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(s,encoding='utf-8',newline='\n')
def put(p,d):save(p,json.dumps(d,ensure_ascii=False,indent=2)+'\n')
def sha(p):
    with p.open('rb') as h:return hashlib.file_digest(h,'sha256').hexdigest()
def tree(p):
    res={}
    if p.is_dir():
        for f in p.rglob('*'):
            need(not f.is_symlink() and not f.is_junction(),'禁止链接 '+str(f))
            if f.is_file() and '__pycache__' not in f.parts:res[f.relative_to(p).as_posix()]=sha(f)
    return dict(sorted(res.items()))
def checkeq(a,b,what):
    if a!=b:raise Stop(what+' 不符 '+', '.join(k for k in set(a)|set(b) if a.get(k)!=b.get(k))[:380])
def fields(p,keys,minimum=8):
    s=read(p)
    for k in keys:
        m=re.search('^'+re.escape(k)+'[：:] *(.+)$',s,re.M)
        need(m and len(m[1].strip())>=minimum and '〔填写〕' not in m[1],p.name+' 请据实填写 '+k)
    return s
def git(*args):
    x=subprocess.run(['git','--no-optional-locks','-c','core.quotePath=false','-c','core.fsmonitor=false',*args],cwd=R,capture_output=True,timeout=60)
    need(x.returncode==0,'Git 操作失败 '+x.stderr.decode('utf8','replace')[:260])
    return x.stdout.decode('utf-8').strip()
def begin(root,master=None):
    global R,P,C,J,D,A,H,T,LOCK,CONTROL
    R=root.absolute();P=R/'_ai_workspace/推演包';CONTROL=master
    H=P/'过程证据';T=P/'事件记录'
    vault=master or P
    C=obj(vault/'配置.json');LOCK=obj(vault/'文件指纹.json')
    need(R.name==C['root'] and R.resolve()==R,'目录不匹配，请关闭本次执行')
    J=R/'projects'/C['project'];D=J/'deliverables';A='projects/'+C['project']+'/'
    for p in (P,H,T, J, R/'.git',R/'.venv',P/'审核回执'):
        need(p.resolve()==p,'目录关联异常 '+str(p))
    for p in (P,J):
        for f in p.rglob('*'):
            need(not f.is_symlink() and not f.is_junction(),'隔离目录不能引用外部路径')
    if master:
        need(sha(P/'文件指纹.json')==sha(vault/'文件指纹.json'),'本地指纹表与总控不一致')
    for k,v in LOCK.items():
        f=R/k
        need(f.is_file() and sha(f)==v,'冻结文件不一致 '+k)
    for sub in ['.agents','templates','tools']:
        checkeq(tree(R/sub),{k[len(sub)+1:]:v for k,v in LOCK.items() if k.startswith(sub+'/')},sub)
    need(Path(git('rev-parse','--show-toplevel'))==R and Path(git('rev-parse','--absolute-git-dir'))==R/'.git','Git 边界不匹配')
    need(git('config','--local','remote.origin.pushurl')=='disabled://local-rehearsal','副本远程推送未禁用')
    for p in (R/'projects').iterdir():
        need(p==J or p.name in ('.gitkeep','文件输入输出放置规范.md'),'出现非本剧本项目 '+p.name)
    need(not any(x.startswith(('GIT_DIR=','GIT_WORK_TREE=','GIT_INDEX_FILE=')) for x in [k+'=' for k in os.environ]),'请使用独立 Git 环境')
def head():return git('rev-parse','HEAD')
def clean():
    need(not git('status','--porcelain','--untracked-files=all'),'存在未提交修改。只提交本项目成果后再收轮，禁止改动框架。')
def raw():
    return {k:v for k,v in tree(J/'inbox').items() if Path(k).name not in ('manifest.md','manifest.json','_放置说明.md')}
def goods():return {k:v for k,v in tree(D).items() if k!='_放置说明.md'}
def tag(n):return 'E%02d'%n
def folders(n):
    e=tag(n);return T/e,H/e
def prior(n):
    if not n:return dict(commit=C['base'],raw={},goods={})
    return obj(folders(n-1)[1]/'封存.json')
def evidence(n):
    a,b=folders(n)
    bundle={'event/'+k:v for k,v in tree(a).items()}
    bundle.update({'proof/'+k:v for k,v in tree(b).items() if k!='封存.json'})
    return bundle
def stateproof(n):
    z=prior(n+1)
    for k,h in z['external'].items():
        f=J/k
        need(f.resolve().is_relative_to(J) and f.is_file() and sha(f)==h,'校验/解析/截图证据改变 '+k)
    checkeq(evidence(n),z['files'],tag(n)+' 证据')
    return z
def history(c,before,after):
    need(re.fullmatch('[0-9a-f]{40}',after),'提交标识无效')
    need(git('rev-parse',after+'^')==before and len(git('rev-list','--parents','-n','1',after).split())==2,'必须一轮一次本地提交，禁止合并或改写历史')
    need(git('log','-1','--format=%s',after).startswith('['+C['project']+'] '+c['id']+' '),'提交标题应以 ['+C['project']+'] '+c['id']+' 开头')
    names=git('diff','--no-renames','--name-only',before,after).splitlines()
    need(names and all(k.startswith(A) for k in names),'提交触及项目外文件')
    for k in ['PROJECT.md','ARTIFACT_INDEX.md','CHANGELOG.md']+(['DECISIONS.md'] if c['decision'] else []):
        need(A+k in names,'缺少状态更新 '+k)
    for k in c['touch']:
        need(A+'deliverables/'+C['files'][k] in names,'目标交付物未变更 '+C['files'][k])
    return names
def ledger():
    cards=obj(P/'首批事件.json')['cards'];prev=C['base'];done=[];passes=[];last={}
    for level,limit in enumerate(C['gates'],1):
        first=0 if level==1 else C['gates'][level-2]+1
        need(len(cards)==limit+1,'投放数量异常')
        for n in range(first,limit+1):
            a,b=folders(n);c=cards[n]
            need(c['id']==tag(n),'事件序号异常')
            if not (b/'封存.json').is_file():break
            z=stateproof(n)
            need(z['id']==tag(n) and z['before']==prev and z['card']==c,'轮次链不连续')
            need(z['paths']==history(c,prev,z['commit']),'提交内容和封存不符')
            need(all(z['raw'].get(k)==v for k,v in last.items()),'历史原件指纹改变')
            last=z['raw'];done.append(z);prev=z['commit']
        pin=P/'审核回执'/('G%d.json'%level)
        if len(done)!=limit+1 or not pin.exists():break
        d=obj(pin)
        need(d['level']==level and d['commit']==prev and d['id']==C['number'],'回执与本阶段不匹配')
        need(d['frozen']==[sha(folders(n)[1]/'封存.json') for n in range(limit+1)],'已审核记录发生变化')
        packet=json.dumps(d['packet'],ensure_ascii=False,sort_keys=True).encode()
        need(hashlib.sha256(packet).hexdigest()==C['tickets'][level-1],'投放包与预留指纹不符')
        if CONTROL:need(sha(pin)==sha(CONTROL/'已签发'/pin.name),'回执和总控原件不符')
        need(read(P/'问题台账.md').startswith(d['issues']),'已审台账只能追加')
        need(read(P/'推演进度.md').startswith(d['progress']),'已审进度只能追加')
        if level==3:need(sha(P/'推演总结.md')==d['summary'],'终审后总结发生变化')
        passes.append(d);cards.extend(d['packet']['cards'])
    n=len(done);level=len(passes)+1
    gate=(level==4 or n==len(cards))
    for p in (T,H):
        for f in p.iterdir():
            need(f.name in {tag(i) for i in range(min(n+1,len(cards)))},'检测到越序文件 '+f.name)
    need({f.name for f in (P/'审核回执').iterdir()}=={'G%d.json'%i for i in range(1,level)},'回执超前或无法匹配')
    live=not gate and (folders(n)[1]/'开轮.json').exists()
    if not live:
        clean();need(head()==prev,'当前 Git 与封存提交不一致')
        checkeq(raw(),prior(n)['raw'],'原始材料')
        checkeq(goods(),prior(n)['goods'],'交付目录')
        if n==0:need(not J.exists(),'项目已存在，不能重复初始化')
    else:
        need(obj(folders(n)[1]/'开轮.json')['before']==prev,'本轮起点不一致')
        need(all(raw().get(k)==v for k,v in last.items()),'原始材料发生变化')
    if done:
        for d in done:
            need(d['issue'] in read(P/'问题台账.md').splitlines(),'台账丢失 '+d['id'])
            need(d['progress'] in read(P/'推演进度.md').splitlines(),'进度丢失 '+d['id'])
    return cards,done,passes,gate,live
def say(st):
    cards,done,passes,gate,live=st;n=len(done);g=len(passes)+1
    print(C['project'],'基线'+('已建' if n else '未建'),'事件 %d/%d'%(max(n-1,0),C['gates'][-1]),'已签发',len(passes))
    if passes:print('最近审核意见',passes[-1]['review'])
    if g==4:print('终审已签发，停止操作。');return
    if gate:
        print('STOP G%d 到达%s。请通知用户交给 Codex，禁止自行放行。'%(g,['早审','中审','终审'][g-1]))
        if g==3:print('先完成推演总结并执行 送审。')
    else:
        print('本阶段截至',tag(C['gates'][g-1]),'当前',('正在执行' if live else '可开轮'),tag(n))
        if live:print(read(folders(n)[0]/'任务.md'))
def invoke(evd,label,cmd):
    t=now()
    try:
        x=subprocess.run([str(R/'.venv/Scripts/python.exe'),'-B','-X','utf8',*map(str,cmd)],cwd=R,capture_output=True,timeout=210)
        res=dict(start=t,end=now(),args=list(map(str,cmd)),code=x.returncode,stdout=x.stdout.decode('utf8','replace'),stderr=x.stderr.decode('utf8','replace'))
    except subprocess.TimeoutExpired:
        res=dict(start=t,end=now(),args=list(map(str,cmd)),code=124,stdout='',stderr='超时，停下检查环境')
    put(evd/(label+'.json'),res);print(res['stdout'],res['stderr'][:480])
    return res['code']
def project_paths(n):
    a,b=folders(n);w=obj(b/'开轮.json')
    return a,b,J/'inbox'/w['day'],J/'changes'/w['work']
def start(c,n):
    a,b=folders(n);need(not a.exists() and not b.exists(),'发现未完成的旧目录，请申请核查')
    day=datetime.date.today().isoformat()
    work=day.replace('-','')+'-'+C['project']+'推演'
    for x in (a,b):x.mkdir()
    put(b/'开轮.json',dict(card=c,before=head(),day=day,work=work,time=now(),goods=goods(),raw=raw()))
    t=c['id']+'｜'+c['request']+'\n通道 '+c['mode']+'。必须实改或核实 '+ '、'.join(C['files'][k] for k in c['touch'])+'。\n'
    t+='决策对照 '+('需补 CR 并更新决策台账，不能代替真人批准。' if c['decision'] else '沿用已确认口径，新增冲突照常提出。')
    t+='\n输入 inbox/'+day+'/　过程 changes/'+work+'/　证据前缀 '+c['id']+'\n'
    save(a/'任务.md',t)
    save(a/'计划.md','\n'.join(k+'：〔填写〕' for k in PRE)+'\n')
    save(a/'复盘.md','\n'.join(k+'：〔填写〕' for k in POST)+'\n')
    print(t)
    if not n:
        rc=invoke(b,'建项',['tools/helpers/init_project.py','--name',C['project']]+(['--with-prototype'] if 'H' in C['files'] else []))
        need(rc==0,'建项失败，保留现场，通知 Codex')
        for f in (P/'起始材料').iterdir():shutil.copyfile(f,J/'inbox'/day/f.name)
    else:
        (J/'inbox'/day).mkdir(exist_ok=True)
    (J/'changes'/work).mkdir(exist_ok=True)
PRE=['业务原话','来源与范围','预期结果','不应改变']
POST=['实际操作','证据定位','预期对照','保留项复查','问题与归因','人工介入','视觉观察','结论']
def prepare(c,n):
    a,b,inp,ch=project_paths(n)
    need(not (b/'预期锁.json').exists(),'本轮已解析，不能覆盖已锁预期')
    fields(a/'计划.md',PRE)
    need(goods()==prior(n)['goods'] and head()==prior(n)['commit'],'必须先锁定预期，再修改交付物')
    old=prior(n)['raw'];new=raw();extra=sorted(set(new)-set(old))
    if not n:checkeq({Path(k).name:new[k] for k in extra},tree(P/'起始材料'),'起始原件')
    elif c['mode']=='完整':
        need(extra and all(k.startswith(inp.name+'/'+c['id']+'-') and new[k] not in old.values() for k in extra),'需先在当日 inbox 放入本轮独立新材料，文件名以 '+c['id']+'- 开头')
    else:need(not extra,'快速通道只接收计划中的口头需求，不另加材料')
    ext={}
    if extra:
        out=ch/'parsed'/c['id']
        rc=invoke(b,'解析',['tools/document-parser/doc_parser.py','--input',inp,'--output',out])
        need(rc==0,'解析工具执行失败，保留证据并停下')
        man=obj(inp/'manifest.json');put(b/'当轮清单.json',man)
        need((inp/'manifest.md').is_file(),'缺少 Markdown 清单')
        for k in extra:
            name=k.split('/',1)[1]
            row=next((v for v in man['files'] if v['relative_path']==name and v['sha256']==new[k]),None)
            need(row,'缺少来源或哈希 '+k)
            f=out/(name.replace('/','__')+'.md')
            need(f.is_file() and new[k] in read(f),'缺少带来源的解析稿 '+name)
            print(row['parse_status'],name)
        ext={f.relative_to(J).as_posix():sha(f) for f in out.rglob('*') if f.is_file()}
    put(b/'预期锁.json',dict(time=now(),plan=sha(a/'计划.md'),raw=new,extra=extra,external=ext))
    print('预期已固定。先阅读解析结果并完成差异分析，校验前检查所有安全交互。')

def inputs(n):
    a,b,inp,ch=project_paths(n)
    need((b/'预期锁.json').is_file(),'先执行 解析，快速通道也必须锁定预期')
    q=obj(b/'预期锁.json');need(q['plan']==sha(a/'计划.md'),'预期锁定后不得补写')
    checkeq(raw(),q['raw'],'原始材料')
    for k,v in q['external'].items():need(sha(J/k)==v,'解析结果被改动 '+k)
    return q
def validate(c,n):
    a,b,inp,ch=project_paths(n);inputs(n)
    i=len(list(b.glob('校验结果*.json')))+1;need(i<=3,'已达初验加两轮修复上限，必须停止转审')
    required=set(C['files'].values())
    missing=required-set(goods());need(not missing,'缺少正式文件 '+'、'.join(missing))
    label=c['id']+'-校验'+str(i);report=ch/(label+'.md');shots=ch/'screenshots'/label
    need(not report.exists() and not shots.exists(),'同名证据已存在，禁止覆盖')
    before=goods()
    code=invoke(b,'原生校验'+str(i),['tools/validators/check_deliverable.py','--target',D,'--report',report,'--screenshots',shots])
    external={f.relative_to(J).as_posix():sha(f) for f in [report]+list(shots.glob('*.png')) if f.is_file()}
    put(b/('校验结果%d.json'%i),dict(code=code,goods=before,external=external))
    need(code in (0,2) and report.exists(),'未通过，保留失败证据，最多修复两轮，达到上限立即停审')
    print('校验退出码',code,'需逐条说明提醒并独立查看本轮截图。不得改写原生报告。')
def close(c,n):
    a,b,inp,ch=project_paths(n);q=inputs(n);e=tag(n)
    i=len(list(b.glob('校验结果*.json')));need(1<=i<=3,'缺少校验或超出次数')
    ext=dict(q['external'])
    for j in range(1,i+1):
        v=obj(b/('校验结果%d.json'%j));ext.update(v['external'])
        need(v['code']==obj(b/('原生校验%d.json'%j))['code'],'校验码不符')
    need(v['code'] in [0,2] and v['goods']==goods(),'最新校验失败或正式文件又有变动，须重新校验')
    need(all(sha(J/k)==h for k,h in ext.items()),'校验证据已被改写')
    report=read(ch/(e+'-校验'+str(i)+'.md'))
    need('[PASS]' in report and '[FAIL]' not in report,'报告无有效通过项或仍有失败')
    if 'H' in C['files']:
        need('HTML 断网运行' in report and re.search(r'安全触发 [1-9]\d* 个',report),'未验证离线运行及安全交互')
        pics=[J/k for k in v['external'] if k.endswith('.png')]
        need(len(pics)>=2 and all(f.stat().st_size>1024 and f.read_bytes()[:8]==b'\x89PNG\r\n\x1a\n' for f in pics),'缺起始/交互截图')
    for f in C['files'].values():
        p=D/f
        need(p.is_file() and p.stat().st_size>50,'交付物缺失或太短 '+f)
        if p.suffix=='.xlsx':
            with zipfile.ZipFile(p) as z:need('xl/workbook.xml' in z.namelist() and not z.testzip(),'Excel 损坏')
    fields(a/'复盘.md',POST)
    dif=ch/(e+'-差异.md');need(dif.is_file() and len(read(dif).strip())>=60,'缺少有来源和影响范围的差异记录 '+dif.name)
    if c['decision']:
        cr=ch/(e+'-确认.md');need(cr.is_file() and 'CR-' in read(cr) and 'DEC-' in read(J/'DECISIONS.md'),'缺问题单或决策台账')
    s=read(P/'问题台账.md');lines=[line for line in s.splitlines() if line.startswith('| '+e+' |')]
    need(lines and len(lines[0])>=35,'在问题台账追加一行，以 | '+e+' | 开头，记录问题或未发现问题的依据')
    if v['code']==2:need('提醒' in read(a/'复盘.md'),'请解释报告中的提醒与处理方式')
    clean();before=prior(n)['commit'];after=head()
    paths=history(c,before,after)
    need(A+dif.relative_to(J).as_posix() in paths,'差异分析未归档')
    fact='| '+e+' | '+now()+' | '+after[:10]+' | '+str(v['code'])+' | 已存证，待独立审查 |'
    with (P/'推演进度.md').open('a',encoding='utf-8') as out:out.write(fact+'\n')
    put(b/'封存.json',dict(id=e,card=c,time=now(),before=before,commit=after,goods=goods(),raw=raw(),paths=paths,
        issue=lines[0],progress=fact,external=ext,files=evidence(n),code=v['code'],tries=i))
    print('已存证 '+e+'，不代表验收通过。')
def summary():
    return fields(P/'推演总结.md',['轮次和提交','目标完成情况','未完成或绕行','高风险与重复问题','人工介入与用时','复现路径','留待终审核实'])
def send(st):
    cards,done,passes,gate,live=st
    need(gate and len(passes)<3,'尚未到达送审节点')
    g=len(passes)+1
    if g==3:summary()
    path=P/('G%d-送审.json'%g)
    put(path,dict(stage=g,number=C['number'],end=done[-1]['id'],commit=head(),time=now(),
        frozen=[sha(folders(i)[1]/'封存.json') for i in range(len(done))],
        issues=sha(P/'问题台账.md'),progress=sha(P/'推演进度.md'),summary=sha(P/'推演总结.md') if g==3 else ''))
    print('STOP｜剧本%d G%d 已送审。至 %s，提交 %s。立即停下，告知用户回 Codex 审核。'%(C['number'],g,done[-1]['id'],head()[:10]))
def run():
    root=Path(__file__).resolve().parents[2]
    need(Path.cwd().resolve()==root and Path(sys.prefix)==root/'.venv','请在副本根目录调用本副本 .venv 的 Python')
    begin(root)
    op=sys.argv[1] if len(sys.argv)>1 else '状态'
    st=ledger();cards,done,passes,gate,live=st
    if op=='状态':say(st);return
    if op=='送审':send(st);return
    need(not gate,'STOP 已到审核节点。禁止开轮，请执行 状态，按要求送审或等待。')
    n=len(done);c=cards[n]
    need(len(sys.argv)==3 and sys.argv[2]==tag(n),'仅允许当前轮 '+tag(n))
    if op=='开轮':
        need(not live,'已开轮，使用 状态 恢复，不得重开')
        start(c,n);return
    need(live,'本轮尚未开轮')
    if op=='解析':prepare(c,n)
    elif op=='校验':validate(c,n)
    elif op=='收轮':close(c,n);say(ledger())
    else:raise Stop('仅支持 状态、开轮、解析、校验、收轮、送审')
if __name__=='__main__':
    try:run()
    except Exception as exc:
        print('STOP｜未完成。',type(exc).__name__,str(exc));sys.exit(1)

