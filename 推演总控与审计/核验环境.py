from pathlib import Path
import subprocess as sp, json,sys,hashlib
M=Path(__file__).resolve().parent
run=M/'启动前检查';run.mkdir(exist_ok=True)
for i in [1,2,3]:
    r=M.parent/('产品工作框架-底座 - 剧本%d'%i)
    py=r/'.venv/Scripts/python.exe'
    out=run/str(i);out.mkdir(exist_ok=True)
    seeds=M/('剧本%d'%i)/'起始材料'
    def call(name,args,codes=(0,)):
        res=sp.run([str(py),'-B','-X','utf8',*map(str,args)],cwd=r,capture_output=True,timeout=120)
        log=(res.stdout+res.stderr).decode('utf-8','replace')
        (out/(name+'.log')).write_text(log,encoding='utf-8')
        print(i,name,res.returncode,log[:220],flush=True)
        assert res.returncode in codes
        return log
    call('基础依赖',['-c','import markitdown,openpyxl,docx,pptx,pdfplumber,pypdfium2,PIL,playwright.sync_api,sys; print(sys.prefix)'])
    for script in ['helpers/init_project','helpers/pack_html','validators/check_deliverable','document-parser/doc_parser']:
        call(script.split('/')[-1],['tools/'+script+'.py','--help'])
    logs=call('首批解析',['tools/document-parser/doc_parser.py','--input',seeds,'--output',out/'parsed','--no-manifest'])
    assert 'blocked' not in logs
    assert len(list((out/'parsed').glob('*.md')))==len(list(seeds.iterdir()))
    call('离线原型验收',['tools/validators/check_deliverable.py','--target',M/'剧本2/起始材料/仓配看板.html','--report',out/'浏览器.md','--screenshots',out/'screenshots'])
    assert len(list((out/'screenshots').glob('*.png')))>=2
    call('材料格式',['tools/validators/check_deliverable.py','--target',seeds,'--report',out/'源材料完整性.md','--screenshots',out/'screenshots'],(0,2))

