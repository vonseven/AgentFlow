"""只在总控运行。复核读取固化副本，永不执行 GLM 目录里的代码。"""
from pathlib import Path
import argparse, sys, runpy, json,hashlib,shutil,traceback
M=Path(__file__).resolve().parent
def main():
    parser=argparse.ArgumentParser(description='逐个审核，默认只检查，签发须提供明确的人工审查记录。')
    parser.add_argument('id',type=int,choices=(1,2,3))
    parser.add_argument('action',choices=['检查','放行'],nargs='?',default='检查')
    parser.add_argument('--gate',choices=['G1','G2','G3'])
    parser.add_argument('--commit')
    args=parser.parse_args()
    V=M/('剧本%d'%args.id)
    engine=runpy.run_path(str(M/'06-推演检查.py'),run_name='master_checker')
    globals().update({k:v for k,v in engine.items() if not k.startswith('_')})
    r=M.parent/('产品工作框架-底座 - 剧本%d'%args.id)
    p=r/'_ai_workspace/推演包'
    begin(r,V)
    st=ledger();cards,done,passed,gate,live=st
    say(st)
    for i,z in enumerate(done):
        e=tag(i);a,b=folders(i)
        fields(a/'计划.md',PRE);fields(a/'复盘.md',POST)
        q=obj(b/'预期锁.json');lock=obj(b/'开轮.json')
        need(q['plan']==sha(a/'计划.md') and q['raw']==z['raw'] and lock['card']==cards[i] and lock['goods']==prior(i)['goods'],'预期或起点异常 '+e)
        need(lock['time']<=q['time']<=z['time'],'时间顺序异常')
        need(z['before']==lock['before'] and z['code'] in (0,2) and 1<=z['tries']<=3,'轮次状态异常')
        need(z['goods'].keys()>=set(obj(V/'配置.json')['files'].values()),'正式产出不全')
        need(bool(q['extra'])==(cards[i]['mode']=='完整'),'通道与原件不符')
        if q['extra']:
            parsed=obj(b/'解析.json');man=obj(b/'当轮清单.json')
            need(parsed['code']==0 and parsed['args'][0]=='tools/document-parser/doc_parser.py','缺解析证据')
            for name in q['extra']:
                need(any(x['sha256']==z['raw'][name] and x['relative_path']==name.split('/',1)[1] for x in man['files']),'清单不能匹配原件')
        if i==0:need(obj(b/'建项.json')['code']==0,'缺建项')
        v=obj(b/('校验结果%d.json'%z['tries']));log=obj(b/('原生校验%d.json'%z['tries']))
        need(v['code']==log['code']==z['code'] and v['goods']==z['goods'] and log['args'][0]=='tools/validators/check_deliverable.py' and '--skip-browser' not in log['args'],'原生校验记录异常')
        need(q['time']<=log['start']<=log['end']<=z['time'],'校验时间与操作不符')
        report=[r/'projects'/obj(V/'配置.json')['project']/k for k in v['external'] if k.endswith('.md')]
        need(len(report)==1 and '[PASS]' in read(report[0]) and '[FAIL]' not in read(report[0]),'校验报告不实')
        if args.id in (1,2):need('HTML 断网运行' in read(report[0]) and sum(x.endswith('.png') for x in v['external'])>=2,'缺少运行证据')
        for key in cards[i]['touch']:
            name=obj(V/'配置.json')['files'][key]
            need(z['goods'][name]!=prior(i)['goods'].get(name),'实质变更检查失败 '+name)
        print(e,z['commit'][:10],'改动文件',len(z['paths']),'校验',z['code'],'修复',z['tries']-1,cards[i]['request'][:65])
    g=len(passed)+1
    if g==4 or not gate:
        need(args.action=='检查','未到节点或已经终审')
        print('总控核对完成。尚无可放行的节点。');return
    code='G%d'%g
    packet=p/(code+'-送审.json')
    need(packet.exists(),'缺送审单，先让执行者运行 送审')
    request=obj(packet)
    frozen=[sha(folders(i)[1]/'封存.json') for i in range(len(done))]
    need(request['stage']==g and request['number']==args.id and request['commit']==head() and request['frozen']==frozen,'送审范围或提交不一致')
    need(request['issues']==sha(p/'问题台账.md') and request['progress']==sha(p/'推演进度.md'),'送审材料已变，重送')
    if g==3:summary();need(request['summary']==sha(p/'推演总结.md'),'最终报告发生变化')
    print('机械核对通过。需独立人工审查，未自动批准。',code,head())
    if args.action=='检查':return
    need(args.gate==code and args.commit==head(),'必须显式匹配当前节点与完整提交')
    review=V/(code+'-审核意见.md')
    body=fields(review,['审查范围','原件与提交','抽查事实','交付复核','问题及归因','放行意见'],10)
    need(('\n审查提交：'+head()+'\n') in body and '\n审核结论：同意放行\n' in body and '〔填写〕' not in body,'未签署或需要补证')
    need(sum(1 for z in done if z['commit'][:10] in body)>=min(len(done),2),'记录至少两个提交简码及独立核验结果')
    payload=obj(V/('后续%d.json'%g))
    pin=dict(id=args.id,level=g,time=now(),commit=head(),frozen=frozen,review=body,
        issues=read(p/'问题台账.md'),progress=read(p/'推演进度.md'),summary=request['summary'],packet=payload)
    receipt=V/'已签发'/(code+'.json')
    local=p/'审核回执'/receipt.name
    need(not local.exists() and not receipt.exists(),'已有回执，不得覆盖')
    put(receipt,pin);shutil.copyfile(receipt,local)
    print('已签发',code,'请让执行者先运行 状态，核读意见。')
if __name__=='__main__':
    try:main()
    except Exception as ex:print('拒绝放行',type(ex).__name__,str(ex));sys.exit(1)

