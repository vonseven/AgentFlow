from pathlib import Path
import json
from docx import Document
from docx.shared import Pt,Cm,RGBColor
from docx.oxml.ns import qn
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill,Alignment
from openpyxl.utils import get_column_letter
from openpyxl.comments import Comment
from openpyxl.worksheet.table import Table,TableStyleInfo
M=Path(__file__).resolve().parent
def brief(folder,name,title,pairs):
    d=Document();s=d.sections[0];s.page_width=Cm(21);s.page_height=Cm(29.7)
    s.left_margin=Cm(2.35);s.right_margin=Cm(2.35);s.top_margin=Cm(2.45);s.bottom_margin=Cm(2)
    def unit(p,t,size,bold=False,col='253452'):
        r=p.add_run(t);r.font.name='Calibri';r.font.size=Pt(size);r._element.rPr.rFonts.set(qn('w:eastAsia'),'微软雅黑');r.font.color.rgb=RGBColor.from_string(col);r.bold=bold
        p.paragraph_format.space_after=Pt(9);p.paragraph_format.line_spacing=1.38
    unit(s.header.paragraphs[0],'业务资料    /    虚构样本                                       产品与运营联合评审',10,True,'456282')
    unit(d.add_paragraph(),title,21,True,'163765')
    for i,(head,txt) in enumerate(pairs,1):
        unit(d.add_paragraph(),'%02d    '%i+head,13,True,'225CC5')
        unit(d.add_paragraph(),txt,11)
    unit(s.footer.paragraphs[0],'本材料只用于工作台演练。所有名称、编号与数值均为虚构。',9,False,'64748B')
    d.save(folder/(name+'.docx'))
def sheet(folder,name,heads,rows,note):
    wb=Workbook();ws=wb.active;ws.title='业务明细'
    ws.append(heads)
    for row in rows:ws.append(row)
    for i,h in enumerate(heads,1):ws.column_dimensions[get_column_letter(i)].width=max(18,len(h)*2+6)
    tab=Table(displayName='SourceData',ref=ws.dimensions);tab.tableStyleInfo=TableStyleInfo(name='TableStyleMedium2',showRowStripes=True);ws.add_table(tab)
    ws.freeze_panes='B2';ws.sheet_view.showGridLines=False
    for i,row in enumerate(ws,1):
        ws.row_dimensions[i].height=28
        for cell in row:
            cell.font=Font(name='Arial',size=11,bold=i==1,color='FFFFFF' if i==1 else '223D66')
            cell.alignment=Alignment(vertical='center',horizontal='center')
            if i==1:cell.fill=PatternFill('solid',fgColor='1B478B')
            if type(cell.value)==int and '元' in heads[cell.column-1]:cell.number_format='#,##0.00'
    ws['A1'].comment=Comment('全部记录均为虚构样本。'+note,'业务组')
    wb.save(folder/(name+'.xlsx'))
def legacy(f,rows):
    html="""<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>青屿仓配 · 库存看板</title><style>
*{box-sizing:border-box}body{margin:0;background:#f5f7fa;color:#111827;font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif}header{background:#14294b;color:white}
nav,main{max-width:1100px;margin:auto;padding:0 24px}nav,.top{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}nav{height:66px}nav strong{display:flex;align-items:center;gap:10px;font-size:17px}nav small{font-size:13px;color:#d7e4ff}
.top{margin:32px 0 18px}h1{font-size:20px;margin:0}small{font-size:13px;color:#4b5563}section,article{background:white;border:1px solid #e5e7eb;border-radius:8px}#kpi{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-bottom:20px}article{padding:18px 22px}article strong{display:block;font-size:28px;line-height:1.45;font-variant-numeric:tabular-nums}
article:last-child strong,.low{color:#b42318}.low{background:#fff2ee;padding:2px 9px;border-radius:5px}section{overflow:hidden}.bar{display:flex;gap:8px;padding:15px;flex-wrap:wrap}button{background:white;color:#374151;border:1px solid #d1d5db;border-radius:6px;font:inherit;padding:8px 18px;cursor:pointer;min-height:44px}button[aria-pressed=true]{background:#1f5eff;color:#fff;border-color:#1f5eff}button:focus-visible{outline:3px solid #0ea5e9;outline-offset:2px}
table{border-collapse:collapse;width:100%;font-size:13px;white-space:nowrap;font-variant-numeric:tabular-nums}td,th{border-top:1px solid #e5e7eb;padding:0 18px;height:44px;text-align:right}th{background:#f7f9fd;color:#4b5563}td:nth-child(-n+3),th:nth-child(-n+3){text-align:left}td:first-child{font-weight:600;color:#234579}footer{color:#4b5563;padding:18px 2px;font-size:13px}
@media(max-width:600px){#kpi{gap:6px}article{padding:10px 6px}article strong{font-size:21px}main,nav{padding:0 12px}}
</style><header><nav><strong><svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="#81d4ff" stroke-width="1.8" aria-hidden="true"><path d="M2 8 12 2l10 6v13H2zM6 21V10h12v11M6 14h12M6 18h12"/></svg>青屿仓配</strong><small>仓库管理　/　只读演示</small></nav></header>
<main><div class="top"><h1>库存看板</h1><small>12 月 15 日盘点　·　单位为件</small></div><div id="kpi" aria-live="polite"></div>
<section><div class="bar"><button data-safe-action="true" aria-pressed="true">全部库存</button><button data-safe-action="true" aria-pressed="false">仅看预警</button></div>
<div style="overflow:auto"><table><thead><tr><th>仓库</th><th>物料编码</th><th>品名</th><th>现存</th><th>锁定</th><th>可用</th><th>安全量</th><th>状态</th></tr></thead><tbody id="items"></tbody></table></div></section>
<footer>可用量等于现存量减锁定量。可用量低于安全量时预警，相等时正常。</footer></main>
<script>
const DATA=__DATA__;
const buttons=Array.from(document.querySelectorAll('button'));
function render(lowOnly){
 const list=DATA.map(([wh,id,item,stock,held,limit])=>({wh,id,item,stock,held,limit,free:stock-held})).filter(v=>!lowOnly||v.free<v.limit);
 const nums=[['库存记录',list.length],['可用总量',list.reduce((s,v)=>s+v.free,0)],['低库存预警',list.filter(v=>v.free<v.limit).length]];
 document.getElementById('kpi').innerHTML=nums.map(([k,n])=>'<article><small>'+k+'</small><strong>'+n+'</strong></article>').join('');
 document.getElementById('items').innerHTML=list.map(v=>'<tr>'+[v.wh,v.id,v.item,v.stock,v.held,v.free,v.limit,v.free<v.limit?'<span class="low">低库存</span>':'正常'].map(t=>'<td>'+t+'</td>').join('')+'</tr>').join('');
 buttons.forEach((b,i)=>b.setAttribute('aria-pressed',String(Boolean(i)===lowOnly)));
}
buttons.forEach((b,i)=>b.addEventListener('click',()=>render(Boolean(i))));render(false)
</script></html>"""
    (f/'仓配看板.html').write_text(html.replace('__DATA__',json.dumps(rows,ensure_ascii=False)),encoding='utf-8')
for i in (1,2,3):
    f=M/('剧本%d'%i)/'起始材料';f.mkdir(exist_ok=True,parents=True)
    if i==1:
        brief(f,'经营周会','禾味餐饮 · 门店经营周会',[('本周要解决的问题','运营主管需要找出毛利偏低的门店。财务希望能逐项核对金额。请交付单文件离线看板、需求说明和测算表。'),('商定口径','金额为含税元。净收入等于收款减退款，食材成本已经冲回退货部分，毛利等于净收入减食材成本。毛利率用毛利除以净收入。整体按汇总金额计算。'),('特殊情形','净收入为零时毛利率显示为短横线，单列待核对，不参与预警。低于 25% 才预警。门店编号是唯一标识。'),('可演示范围','支持门店列表、预警筛选及返回全部，汇总跟随筛选变化。门店周报为截至 12 月 15 日的一期快照，只需要只读展示。')])
        sheet(f,'经营测算',['门店编号','门店名称','片区','收款（元）','退款（元）','食材成本（元）'],[['S01','湖滨','东区',1100,100,750],['S02','青石','西区',800,0,640],['S03','书院','东区',80,80,0],['S04','云桥','西区',2400,400,1000]],'退款为正数，成本已冲回。')
    elif i==2:
        rows=[['北仓','M01','保温袋',100,35,70],['南仓','M01','保温袋',80,10,70],['北仓','M02','封箱带',54,4,40],['南仓','M03','标签纸',6,6,12],['西仓','M04','周转箱',130,25,80],['西仓','M02','封箱带',80,15,50]]
        sheet(f,'库存台账',['仓库','物料编码','品名','现存量','锁定量','安全量'],rows,'仓库和物料编码共同定位一行。')
        legacy(f,rows)
        (f/'库存需求.md').write_text('# 青屿仓配 · 已上线功能\n\n## 统计与预警\n\n按仓库与物料编码双键统计，数量单位为件。可用量等于现存量减锁定量，低于安全量才预警，相等时正常。\n\n## 只读看板\n\n全部库存和仅看预警两种视图。记录数、可用总量和预警行数跟随筛选联动。视图切换不改变原始数据。\n\n## 交接说明\n\n以 12 月 15 日库存台账为原始数据。旧原型需要能离线演示，不允许触发真实出入库。\n',encoding='utf-8')
    else:
        brief(f,'工单制度','澄明服务 · 工单响应规则',[('已批准口径','以工单号为唯一键，初次响应耗时按自然分钟计算。P1 在 30 分钟内、P2 在 120 分钟内首响即达标。恰好达到上限算达标。'),('月报统计','已撤销记录从分母剔除，仍在明细保留。没有首响时间的在办工单单列为待核实，不按零分钟处理，暂不进达标率。'),('交付范围','修订现有制度 Word 和明细 Excel，并提供便于跨部门核对的规则说明。不得出现真实人员姓名或联系方式。'),('文件优先级','产品负责人批准的制度高于部门草稿。业务意见可以提请变更，未确认前保持现有标准。')])
        sheet(f,'工单明细',['工单号','优先级','状态','首响分钟','部门'],[['Q01','P1','已完成',30,'运营'],['Q02','P2','已完成',121,'服务'],['Q03','P1','已撤销',42,'运营'],['Q04','P2','在办',None,'服务'],['Q05','P1','已完成',18,'运营'],['Q06','P2','已完成',120,'渠道']],'空白为没有数据。撤销仍须保留原始明细。')
        (f/'部门草案.txt').write_text('渠道组早会草稿，尚未审批。有人希望 P1 改为 20 分钟并把撤销单计入分母，能否下周讨论？',encoding='utf-8')

