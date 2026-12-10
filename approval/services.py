"""三类固定业务的校验与顺序审批。每次状态变更在同一事务内完成。"""
import hashlib, json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Q, F
from django.utils import timezone
from .models import *
from .permissions import can_apply

class BusinessError(Exception):
 def __init__(self,message,status=400): self.message=message; self.status=status

def visible_applications(user):
 # 查询授权仅覆盖已提交申请，草稿只允许申请人本人查看。
 if not user.is_authenticated or not user.is_active:
  return Application.objects.none()
 own=Q(applicant=user)
 assigned=Q(nodes__assignee=user) & ~Q(status='DRAFT')
 grants=DataGrant.objects.filter(user=user)
 if grants.filter(enterprise=True).exists():
  return Application.objects.filter(own | ~Q(status='DRAFT')).distinct()
 departments=grants.filter(enterprise=False).values('department_id')
 authorized=Q(department_id__in=departments) & ~Q(status='DRAFT')
 return Application.objects.filter(own | assigned | authorized).distinct()

def require_text(value,label,limit=300):
 value=str(value or '').strip()
 if not value or len(value)>limit: raise BusinessError(f'{label}必填，且最多{limit}字。')
 return value

def money(value,label,positive=False,places=2):
 try:
  n=Decimal(str(value))
  if not n.is_finite() or n<0 or (positive and n<=0) or n>=Decimal('1000000000000') or n.as_tuple().exponent < -places: raise ValueError()
  return n
 except (InvalidOperation, ValueError, TypeError): raise BusinessError(f'{label}须为有效的非负数，最多{places}位小数'+('且必须大于0。' if positive else '。'))

def day(value,label):
 try: return date.fromisoformat(value)
 except (ValueError,TypeError): raise BusinessError(f'{label}须填写有效日期。')

def file_ids(app,values,used=None):
 if not isinstance(values,list): raise BusinessError('附件列表格式错误。')
 try: ids=[int(x) for x in values]
 except (ValueError,TypeError): raise BusinessError('附件编号错误。')
 files=list(app.attachments.filter(id__in=ids))
 if len(files)!=len(ids): raise BusinessError('附件重复、已删除或不属于该申请。')
 if used is not None:
  for f in files:
   if f.id in used or f.sha256 in used: raise BusinessError('同一张报销单不能重复使用同一票据。')
   used.update([f.id,f.sha256])
 return files

def validate_business(app):
 d=app.payload
 require_text(app.title,'标题',160)
 if not isinstance(d,dict): raise BusinessError('表单格式不正确。')
 rows=d.get('items',[])
 if not isinstance(rows,list) or not all(isinstance(r,dict) for r in rows) or len(rows)>100: raise BusinessError('明细最多100条。')
 total=Decimal('0.00')
 if app.kind=='purchase':
  require_text(d.get('reason'),'采购原因',3000);day(d.get('expected_date'),'期望到货日期')
  budget=money(d.get('budget'),'预算上限')
  if not rows: raise BusinessError('至少填写一条采购明细。')
  app.purchase_items.all().delete();app.quotes.all().delete()
  for r in rows:
   qty=money(r.get('quantity'),'数量',True,3);price=money(r.get('unit_price'),'单价')
   amount=(qty*price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
   if amount>=Decimal('1000000000000'): raise BusinessError('行金额超出范围。')
   PurchaseItem.objects.create(application=app,name=require_text(r.get('name'),'物品名称',120),spec=str(r.get('spec',''))[:120],quantity=qty,unit=require_text(r.get('unit'),'单位',20),unit_price=price,amount=amount)
   total+=amount
  quotes=d.get('quotes',[])
  if not isinstance(quotes,list) or not all(isinstance(r,dict) for r in quotes) or not 1<=len(quotes)<=20: raise BusinessError('请填写1至20家供应商报价。')
  if len(quotes)<2: require_text(d.get('single_source_reason'),'单一来源原因',3000)
  seen=set(); selected=[]; amounts=[]
  for r in quotes:
   supplier=require_text(r.get('supplier'),'供应商名称',120)
   if supplier.casefold() in seen: raise BusinessError('供应商名称不能重复。')
   seen.add(supplier.casefold());amount=money(r.get('amount'),'报价金额');amounts.append(amount)
   files=file_ids(app,r.get('files',[]))
   basis=str(r.get('basis','')).strip()
   if not basis and not files: raise BusinessError('每家供应商须填写报价依据或上传报价附件。')
   url=str(r.get('url','')).strip()
   if url:
    try: URLValidator(schemes=['http','https'])(url)
    except ValidationError: raise BusinessError('购买链接须为有效的HTTP或HTTPS地址。')
    if not files: raise BusinessError('线上采购须上传截图。')
   q=Quote.objects.create(application=app,supplier=supplier,quoted_date=day(r.get('quoted_date'),'报价日期'),amount=amount,basis=basis,url=url,selected=bool(r.get('selected')))
   app.attachments.filter(id__in=[x.id for x in files]).update(quote=q)
   if q.selected: selected.append(q)
  if len(selected)!=1: raise BusinessError('必须选择且只能选择一家供应商。')
  require_text(d.get('selection_reason'),'选择理由',3000)
  if selected[0].amount>min(amounts): require_text(d.get('non_lowest_reason'),'非最低价原因',3000)
  if total>budget: raise BusinessError('采购预计总额超过预算上限。')
 elif app.kind=='travel':
  for k,label in [('origin','出发地点'),('destination','目的地'),('purpose','出差目的'),('transport','交通方式')]: require_text(d.get(k),label,3000)
  try:
   start=datetime.fromisoformat(d.get('start_at',''));end=datetime.fromisoformat(d.get('end_at',''))
   if start.tzinfo or end.tzinfo: raise ValueError()
  except (ValueError,TypeError): raise BusinessError('请填写有效的开始和结束时间。')
  if end<start: raise BusinessError('结束时间不得早于开始时间。')
  d['days']=(end.date()-start.date()).days+1
  total=money(d.get('budget'),'差旅预算')
  if total==0: require_text(d.get('zero_reason'),'零预算说明',3000)
 elif app.kind=='reimbursement':
  require_text(d.get('description'),'报销说明',3000)
  if app.related_id:
   if not Application.objects.filter(id=app.related_id,applicant=app.applicant,status='APPROVED',kind__in=['purchase','travel']).exists(): raise BusinessError('只能关联本人已通过的差旅或采购申请。')
  else: require_text(d.get('independent_reason'),'独立报销说明',3000)
  if not rows: raise BusinessError('至少填写一条有效费用。')
  app.expenses.all().delete();used=set()
  for r in rows:
   category=r.get('category')
   if category not in dict(ExpenseItem.CATEGORIES): raise BusinessError('费用类型无效。')
   amount=money(r.get('amount'),'费用金额',True)
   no_receipt=bool(r.get('no_receipt'));reason=str(r.get('no_receipt_reason','')).strip()
   files=file_ids(app,r.get('files',[]),used)
   if no_receipt:
    require_text(reason,'无票原因',300)
    if files: raise BusinessError('无票支出请移除票据，或取消无票选项。')
   elif not files: raise BusinessError('每条费用须附票据；无票须明确勾选例外并写原因。')
   row=ExpenseItem.objects.create(application=app,category=category,occurred_on=day(r.get('occurred_on'),'发生日期'),purpose=require_text(r.get('purpose'),'用途',300),amount=amount,no_receipt=no_receipt,no_receipt_reason=reason,receipt_number=str(r.get('receipt_number',''))[:100])
   app.attachments.filter(id__in=[x.id for x in files]).update(expense=row)
   total+=amount
 else: raise BusinessError('业务类型不支持。')
 if total>=Decimal('1000000000000'): raise BusinessError('合计金额超出范围。')
 app.amount=total; app.payload=d
 return total

def resolve_route(app):
 setting=SystemSetting.objects.filter(key='threshold').first()
 threshold=money(setting.value if setting else '10000.00','审批阈值',True)
 route=[]
 purposes=['head','finance']+(['leader'] if app.amount>=threshold else [])
 for purpose in purposes:
  query=ApproverAssignment.objects.filter(purpose=purpose,department_id=app.department_id if purpose=='head' else None)
  if query.count()!=1: raise BusinessError('审批人员配置缺失或不唯一，请联系管理员。')
  assignment=query.get();u=assignment.primary
  if not u.is_active or not u.confirmed or u.id==app.applicant_id: u=assignment.alternate
  if not u or not u.is_active or not u.confirmed or u.id==app.applicant_id: raise BusinessError('审批人不可用或将审批本人申请，请配置非本人的替代人。')
  route.append({'order':len(route)+1,'name':dict(ApproverAssignment.PURPOSES)[purpose],'user_id':u.id,'name_snapshot':str(u)})
 return route,str(threshold)

def notify(app,recipient,title,event):
 Notification.objects.get_or_create(recipient=recipient,event_key=f'{app.id}:{app.version}:{event}',defaults={'application':app,'title':title})

def digest_payload(action,version,opinion):
 return hashlib.sha256(json.dumps([action,str(version),opinion],ensure_ascii=False).encode()).hexdigest()

@transaction.atomic
def transition(app_id,user,action,version,key,opinion='',node_id=None):
 app=Application.objects.select_for_update().get(pk=app_id)
 if action in ['submit','withdraw'] and app.applicant_id!=user.id: raise BusinessError('只能操作本人申请。',403)
 if not key or len(key)>100: raise BusinessError('操作令牌无效，请刷新页面。')
 digest=digest_payload(action,version,opinion)
 old=ActionRequest.objects.filter(application=app,actor=user,action=action,key=key).first()
 if old:
  if old.digest!=digest: raise BusinessError('同一操作令牌不能用于不同内容。',409)
  return app
 try: version=int(version)
 except (ValueError,TypeError): raise BusinessError('版本号无效。',409)
 if app.version!=version: raise BusinessError('申请状态已变化，请刷新后操作。',409)
 previous_status=app.status
 if action=='submit':
  if not can_apply(user): raise BusinessError('请先确认部门，且所属部门必须为启用状态。',403)
  if app.status!='DRAFT': raise BusinessError('只有草稿可以提交。',409)
  app.department=user.department
  validate_business(app)
  route,threshold=resolve_route(app)
  app.snapshot={'applicant':str(user),'department':str(app.department),'payload':app.payload,'threshold':threshold,'route':route,'amount':str(app.amount)}
  app.status='IN_REVIEW';app.submitted_at=timezone.now()
  for r in route:
   ApprovalNode.objects.create(application=app,order=r['order'],name=r['name'],assignee_id=r['user_id'],status='PENDING' if r['order']==1 else 'WAITING')
 elif action=='withdraw':
  if app.status!='IN_REVIEW': raise BusinessError('当前申请不可撤回。',409)
  app.status='WITHDRAWN'
 elif action in ['approve','reject']:
  if not user.is_active or not user.confirmed: raise BusinessError('当前账号未确认或已停用。',403)
  if app.status!='IN_REVIEW': raise BusinessError('申请状态已变化。',409)
  node=app.nodes.select_for_update().filter(status='PENDING').first()
  if not node or node.id!=node_id: raise BusinessError('该节点已处理或尚未激活。',409)
  if node.assignee_id!=user.id or app.applicant_id==user.id: raise BusinessError('只能审批分配给自己的当前节点，禁止自审。',403)
  if action=='reject': require_text(opinion,'驳回原因',3000)
  node.status='APPROVED' if action=='approve' else 'REJECTED';node.finished_at=timezone.now();node.save()
  if action=='reject': app.status='REJECTED'
  else:
   nxt=app.nodes.filter(status='WAITING').first()
   if nxt: nxt.status='PENDING';nxt.save()
   else: app.status='APPROVED'
 else: raise BusinessError('操作无效。')
 # 版本条件更新是额外保护，MySQL行锁负责并发串行化。
 updated=Application.objects.filter(pk=app.pk,version=version,status=previous_status).update(version=F('version')+1,status=app.status,department=app.department,amount=app.amount,payload=app.payload,snapshot=app.snapshot,submitted_at=app.submitted_at,updated_at=timezone.now())
 if updated!=1: raise BusinessError('状态已变化，请刷新。',409)
 app.version+=1
 ApprovalRecord.objects.create(application=app,node=node if action in ['approve','reject'] else None,actor=user,action=action,opinion=opinion,result=app.status,version=app.version)
 if app.status in ['WITHDRAWN','REJECTED']:
  active=list(app.nodes.filter(status='PENDING'))
  app.nodes.filter(status__in=['PENDING','WAITING']).update(status='CANCELLED')
  if action=='withdraw':
   for n in active: notify(app,n.assignee,'申请已撤回，待办已取消','withdraw-task')
 if app.status=='IN_REVIEW':
  current=app.nodes.get(status='PENDING');notify(app,current.assignee,'收到新待办：'+app.title,'new-task')
 else: notify(app,app.applicant,app.get_status_display()+'：'+app.title,'result')
 ActionRequest.objects.create(application=app,actor=user,action=action,key=key,digest=digest)
 return app
