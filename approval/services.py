"""业务校验与顺序审批。每次状态变更在同一事务内完成。"""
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

def optional_text(value, label, limit=3000):
 if value is None: return ''
 if not isinstance(value,str) or len(value.strip())>limit:
  raise BusinessError(f'{label}格式错误或超过{limit}字。')
 return value.strip()

def clean_payload(kind,payload):
 # 草稿允许留空，但字段类型、长度和行数仍须检查。
 if not isinstance(payload,dict): raise BusinessError('表单格式错误。')
 fields={
  'purchase': {'reason':3000,'expected_date':30,'project':300,'budget':100,'selection_reason':3000,'non_lowest_reason':3000,'single_source_reason':3000},
  'travel': {'origin':300,'destination':300,'start_at':40,'end_at':40,'purpose':3000,'companions':300,'transport':300,'budget':100,'zero_reason':3000},
  'reimbursement': {'description':3000,'independent_reason':3000},
 }
 labels={'reason':'采购原因','expected_date':'期望到货日期','project':'所属项目','budget':'预算',
         'selection_reason':'选择供应商理由','non_lowest_reason':'非最低价原因','single_source_reason':'单一来源原因',
         'origin':'出发地点','destination':'目的地','start_at':'开始时间','end_at':'结束时间',
         'purpose':'用途或目的','companions':'同行人员','transport':'交通方式','zero_reason':'零预算说明',
         'description':'报销说明','independent_reason':'独立报销说明','name':'物品名称','spec':'规格',
         'quantity':'数量','unit':'单位','unit_price':'单价','supplier':'供应商名称','quoted_date':'报价日期',
         'amount':'金额','basis':'报价依据','url':'购买链接','category':'费用类型','occurred_on':'发生日期',
         'receipt_number':'票据号码','no_receipt_reason':'无票原因'}
 def read_fields(source,limits):
  out={}
  for key,limit in limits.items():
   value=source.get(key,'')
   if key in ['budget','amount','quantity','unit_price'] and type(value) in (int,float): value=str(value)
   out[key]=optional_text(value,labels[key],limit)
  return out
 d=read_fields(payload,fields[kind])
 def read_rows(key,limits,maximum,flag=None,attachments=False):
  rows=payload.get(key,[])
  if not isinstance(rows,list) or len(rows)>maximum or not all(isinstance(r,dict) for r in rows):
   raise BusinessError(('供应商报价' if key=='quotes' else '业务明细')+f'格式错误或超过{maximum}条。')
  result=[]
  for r in rows:
   item=read_fields(r,limits)
   if flag:
    value=r.get(flag,False)
    if not isinstance(value,bool): raise BusinessError('勾选项格式错误，请重新选择。')
    item[flag]=value
   if attachments:
    ids=r.get('files',[])
    if not isinstance(ids,list) or len(ids)>20 or any(type(i) is not int or not 0<i<2**63 for i in ids):
     raise BusinessError('附件列表格式错误。')
    item['files']=ids
   result.append(item)
  return result
 if kind=='purchase':
  d['items']=read_rows('items',{'name':120,'spec':120,'quantity':100,'unit':20,'unit_price':100},100)
  d['quotes']=read_rows('quotes',{'supplier':120,'quoted_date':30,'amount':100,'basis':3000,'url':1000},20,'selected',True)
 elif kind=='reimbursement':
  d['items']=read_rows('items',{'category':20,'occurred_on':30,'purpose':300,'amount':100,'receipt_number':100,'no_receipt_reason':300},100,'no_receipt',True)
 return d

def travel_days(data):
 try:
  start=datetime.fromisoformat(data.get('start_at',''));end=datetime.fromisoformat(data.get('end_at',''))
  if start.tzinfo or end.tzinfo: raise ValueError()
 except (ValueError,TypeError): raise BusinessError('请填写有效的开始和结束时间。')
 if end<start: raise BusinessError('结束时间不得早于开始时间。')
 return (end.date()-start.date()).days+1

def business_preview(app):
 if app.kind=='custom':
  from workflow.services import preview
  return preview(app)
 # 草稿不写入正式明细表；只计算预览金额，提交时仍会完整校验。
 if app.status!='DRAFT':
  quotes=list(app.quotes.prefetch_related('files'));expenses=list(app.expenses.prefetch_related('receipts'))
  quotes=[{'supplier':q.supplier,'amount':q.amount,'selected':q.selected,'quoted_date':q.quoted_date,'basis':q.basis,'url':q.url,'files':list(q.files.all())} for q in quotes]
  expenses=[{'category':e.category,'amount':e.amount,'occurred_on':e.occurred_on,'purpose':e.purpose,'receipt_number':e.receipt_number,'no_receipt':e.no_receipt,'no_receipt_reason':e.no_receipt_reason,'receipts':list(e.receipts.all())} for e in expenses]
  return {'payload':app.snapshot.get('payload',app.payload),'display_amount':app.amount,
          'purchase_rows':app.purchase_items.all(),'quote_rows':quotes,'expense_rows':expenses}
 data=clean_payload(app.kind,app.payload)
 files={f.id:f for f in app.attachments.all()}
 total=Decimal('0.00');complete=True
 for row in data.get('items',[]):
  try:
   if app.kind=='purchase':
    qty=money(row['quantity'],'数量',True,3);price=money(row['unit_price'],'单价')
    amount=(qty*price).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
    if amount>=Decimal('1000000000000'): raise BusinessError('行金额超出范围。')
   else: amount=money(row['amount'],'费用金额',True)
   row['amount']=amount;total+=amount
  except BusinessError:
   row['amount']=None;complete=False
  row['receipts']=[files[i] for i in row.get('files',[]) if i in files]
 for row in data.get('quotes',[]):
  row['files']=[files[i] for i in row['files'] if i in files]
  if row['url']:
   try: URLValidator(schemes=['http','https'])(row['url'])
   except ValidationError: row['url']=''
 if app.kind=='travel':
  try: total=money(data['budget'],'差旅预算')
  except BusinessError: complete=False
  try: data['days']=travel_days(data)
  except BusinessError: pass
 elif not data['items']: complete=False
 return {'payload':data,'display_amount':total if complete and total<Decimal('1000000000000') else None,
         'purchase_rows':data.get('items',[]),'quote_rows':data.get('quotes',[]),'expense_rows':data.get('items',[])}

def require_text(value,label,limit=300):
 value=optional_text(value,label,limit)
 if not value or len(value)>limit: raise BusinessError(f'{label}必填，且最多{limit}字。')
 return value

def money(value,label,positive=False,places=2):
 try:
  if isinstance(value,bool) or not isinstance(value,(str,int,float,Decimal)): raise ValueError()
  n=Decimal(str(value))
  if not n.is_finite() or n<0 or (positive and n<=0) or n>=(Decimal('1000000000') if places==3 else Decimal('1000000000000')) or n.as_tuple().exponent < -places: raise ValueError()
  return n
 except (InvalidOperation, ValueError, TypeError): raise BusinessError(f'{label}须为有效的非负数，最多{places}位小数且不能超出范围'+('且必须大于0。' if positive else '。'))

def day(value,label):
 try: return date.fromisoformat(value)
 except (ValueError,TypeError): raise BusinessError(f'{label}须填写有效日期。')

def check_file_references(app, payload):
    # 草稿可缺少票据，但不能带入其他申请或已删除的附件编号。
    ids = set()
    for key in ('items', 'quotes'):
        for row in payload.get(key, []):
            ids.update(row.get('files', []))
    if ids and app.attachments.filter(pk__in=ids, uploader_id=app.applicant_id).count() != len(ids):
        raise BusinessError('附件已删除或不属于该申请，请重新选择。')


def file_ids(app,values,used=None):
 if not isinstance(values,list): raise BusinessError('附件列表格式错误。')
 try: ids=[int(x) for x in values]
 except (ValueError,TypeError): raise BusinessError('附件编号错误。')
 files=list(app.attachments.filter(id__in=ids,uploader_id=app.applicant_id))
 if len(files)!=len(ids): raise BusinessError('附件重复、已删除或不属于该申请。')
 if used is not None:
  for f in files:
   if f.id in used or f.sha256 in used: raise BusinessError('同一张报销单不能重复使用同一票据。')
   used.update([f.id,f.sha256])
 return files

@transaction.atomic
def validate_business(app):
 d=clean_payload(app.kind,app.payload)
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
  seen=set(); selected=[]; amounts=[];used_files=set()
  for r in quotes:
   supplier=require_text(r.get('supplier'),'供应商名称',120)
   if supplier.casefold() in seen: raise BusinessError('供应商名称不能重复。')
   seen.add(supplier.casefold());amount=money(r.get('amount'),'报价金额');amounts.append(amount)
   files=file_ids(app,r.get('files',[]))
   if used_files.intersection(f.id for f in files): raise BusinessError('同一附件不能同时归属多家供应商。')
   used_files.update(f.id for f in files)
   basis=str(r.get('basis','')).strip()
   if not basis and not files: raise BusinessError('每家供应商须填写报价依据或上传报价附件。')
   url=str(r.get('url','')).strip()
   if url:
    try: URLValidator(schemes=['http','https'])(url)
    except ValidationError: raise BusinessError('购买链接须为有效的HTTP或HTTPS地址。')
    if not any(f.mime in ['image/jpeg','image/png'] for f in files): raise BusinessError('线上采购须上传并关联JPEG或PNG截图。')
   q=Quote.objects.create(application=app,supplier=supplier,quoted_date=day(r.get('quoted_date'),'报价日期'),amount=amount,basis=basis,url=url,selected=bool(r.get('selected')))
   app.attachments.filter(id__in=[x.id for x in files]).update(quote=q)
   if q.selected: selected.append(q)
  if len(selected)!=1: raise BusinessError('必须选择且只能选择一家供应商。')
  require_text(d.get('selection_reason'),'选择理由',3000)
  if selected[0].amount>min(amounts): require_text(d.get('non_lowest_reason'),'非最低价原因',3000)
  if total>budget: raise BusinessError('采购预计总额超过预算上限。')
 elif app.kind=='travel':
  for k,label in [('origin','出发地点'),('destination','目的地'),('purpose','出差目的'),('transport','交通方式')]: require_text(d.get(k),label,3000)
  d['days']=travel_days(d)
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
    setting = SystemSetting.objects.filter(key='threshold').first()
    threshold = money(setting.value if setting else '10000.00', '审批阈值', True)
    purposes = ['head', 'finance']
    if app.amount >= threshold:
        purposes.append('leader')
    route = []
    for purpose in purposes:
        name = dict(ApproverAssignment.PURPOSES)[purpose]
        department_id = app.department_id if purpose == 'head' else None
        assignments = ApproverAssignment.objects.select_related('primary', 'alternate')
        try:
            assignment = assignments.get(purpose=purpose, department_id=department_id)
        except (ApproverAssignment.DoesNotExist, ApproverAssignment.MultipleObjectsReturned):
            raise BusinessError(f'{name}配置缺失或不唯一，请联系管理员。')
        for person in (assignment.primary, assignment.alternate):
            if person and person.is_active and person.confirmed and person.pk != app.applicant_id:
                break
        else:
            raise BusinessError(f'{name}不可用或将审批本人申请，请配置非本人的替代人。')
        route.append({'order': len(route) + 1, 'name': name, 'purpose': purpose,
                      'user_id': person.pk, 'name_snapshot': str(person)})
    return route, str(threshold)


def notify(app, recipient, title, event):
    Notification.objects.get_or_create(
        recipient=recipient, event_key=f'{app.pk}:{app.version}:{event}',
        defaults={'application': app, 'title': title})


def submit_draft(app, user):
    if not can_apply(user):
        raise BusinessError('请先确认部门，且所属部门必须为启用状态。', 403)
    if app.status != 'DRAFT':
        raise BusinessError('只有草稿可以提交。', 409)
    app.department = user.department
    for attachment in app.attachments.all():
        if attachment.uploader_id != app.applicant_id:
            raise BusinessError('附件不属于申请人。')
        if not attachment.file.storage.exists(attachment.file.name):
            raise BusinessError(f'附件“{attachment.original_name}”不存在，请删除后重新上传。')
    if app.kind == 'custom':
        from workflow.services import submission_snapshot
        business = submission_snapshot(app, user)
    else:
        validate_business(app)
        route, threshold = resolve_route(app)
        basis = {'purchase': '采购预计总额', 'travel': '差旅预算', 'reimbursement': '报销合计'}
        business = {
            'payload': app.payload, 'amount': str(app.amount), 'amount_basis': basis[app.kind],
            'threshold': threshold, 'comparison': '>=', 'route': route,
        }
    app.snapshot = {
        'applicant_id': user.pk, 'applicant': str(user),
        'department_id': app.department_id, 'department': str(app.department),
        'title': app.title, 'note': app.note, 'related_id': app.related_id,
        **business,
    }
    app.status = 'IN_REVIEW'
    app.submitted_at = timezone.now()
    for step in app.snapshot['route']:
        app.nodes.create(order=step['order'], name=step['name'], assignee_id=step['user_id'],
                         status='PENDING' if step['order'] == 1 else 'WAITING')


def current_step(app):
    if app.status != 'IN_REVIEW':
        raise BusinessError('申请已结束或尚未提交，请刷新详情。', 409)
    try:
        return app.nodes.select_for_update().get(status='PENDING')
    except (ApprovalNode.DoesNotExist, ApprovalNode.MultipleObjectsReturned):
        raise BusinessError('当前审批节点异常，请联系管理员。', 409)


def decide(app, node, user, action, node_id, opinion):
    if node.id != node_id:
        raise BusinessError('该节点已处理或尚未激活。', 409)
    if not user.is_active or not user.confirmed:
        raise BusinessError('当前账号未确认或已停用。', 403)
    if node.assignee_id != user.id or app.applicant_id == user.id:
        raise BusinessError('只能审批分配给自己的当前节点，禁止自审。', 403)
    if action == 'reject':
        require_text(opinion, '驳回原因', 3000)
        node.status = 'REJECTED'
        app.status = 'REJECTED'
    else:
        node.status = 'APPROVED'
        if node.order == len(app.snapshot['route']):
            app.status = 'APPROVED'
        else:
            activated = app.nodes.filter(order=node.order + 1, status='WAITING').update(status='PENDING')
            if activated != 1:
                raise BusinessError('下一审批节点异常，请联系管理员。', 409)
    node.finished_at = timezone.now()
    node.save(update_fields=['status', 'finished_at'])


@transaction.atomic
def transition(app_id, user, action, version, key, opinion='', node_id=None):
    # 所有操作先锁同一张申请，再验证版本和处理节点。
    try:
        app = Application.objects.select_for_update().get(pk=app_id)
    except Application.DoesNotExist:
        raise BusinessError('申请已删除，请刷新列表。', 409)
    if action not in ('submit', 'withdraw', 'approve', 'reject'):
        raise BusinessError('操作无效。')
    if action in ('submit', 'withdraw') and app.applicant_id != user.pk:
        raise BusinessError('只能操作本人申请。', 403)
    if not key or not key.strip() or len(key) > 100:
        raise BusinessError('操作令牌无效，请刷新页面。')
    try:
        version = int(version)
    except (TypeError, ValueError):
        raise BusinessError('版本号无效。', 409)
    opinion = optional_text(opinion, '审批意见', 3000)
    content = [action, str(version), opinion]
    if action in ('approve', 'reject'):
        content.append(node_id)
    digest = hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()
    old = ActionRequest.objects.filter(application=app, actor=user, action=action, key=key).first()
    if old:
        if old.digest != digest:
            raise BusinessError('同一操作令牌不能用于不同内容。', 409)
        # 每个成功版本只有一条动作记录，后续审批不改变该次结果。
        return app.records.get(version=version + 1, actor=user, action=action)
    if version != app.version:
        raise BusinessError('申请状态已变化，请刷新后操作。', 409)

    previous_status = app.status
    node = None
    user = User.objects.select_related('department').get(pk=user.pk)
    if action == 'submit':
        submit_draft(app, user)
    else:
        current = current_step(app)
        if action == 'withdraw':
            app.status = 'WITHDRAWN'
        else:
            node = current
            decide(app, node, user, action, node_id, opinion)

    if app.status in ('WITHDRAWN', 'REJECTED'):
        app.nodes.filter(status__in=['PENDING', 'WAITING']).update(
            status='CANCELLED', finished_at=timezone.now())
    changes = {'status': app.status, 'version': F('version') + 1, 'updated_at': timezone.now()}
    if action == 'submit':
        changes.update(department=app.department, amount=app.amount, payload=app.payload,
                       snapshot=app.snapshot, submitted_at=app.submitted_at)
    updated = Application.objects.filter(pk=app.pk, version=version, status=previous_status).update(**changes)
    if updated != 1:
        raise BusinessError('申请状态已变化，请刷新后操作。', 409)
    app.version += 1
    record = ApprovalRecord.objects.create(application=app, node=node, actor=user, action=action,
                                            opinion=opinion, result=app.status, version=app.version)
    if action == 'withdraw':
        notify(app, current.assignee, '申请已撤回，待办已取消：' + app.title, 'withdraw-task')
    if app.status == 'IN_REVIEW':
        pending = current_step(app)
        notify(app, pending.assignee, '收到新待办：' + app.title, 'new-task')
    else:
        notify(app, app.applicant, app.status_label + '：' + app.title, 'result')
    ActionRequest.objects.create(application=app, actor=user, action=action, key=key, digest=digest)
    if app.kind == 'custom':
        Audit.objects.create(actor=user, action='自定义审批' + record.action_label,
                             target=app.number, detail={'version': app.version, 'status': app.status})
    return record
