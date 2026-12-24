import hashlib, json, uuid
from datetime import datetime, timedelta
from pathlib import Path
from decimal import Decimal
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.core.paginator import Paginator
from django.db import transaction, IntegrityError
from django.db.models import Q, Sum, Count, Max
from django.http import JsonResponse, FileResponse, HttpResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST
from PIL import Image
from .models import *
from .forms import (RegisterForm, ProfileForm, UserAccessForm, DepartmentForm,
                    DepartmentStateForm, AssignmentForm, GrantForm)
from .permissions import manager_required, can_apply
from .services import (visible_applications, transition, BusinessError, money,
                       clean_payload, business_preview)

def register(request):
 if request.user.is_authenticated: return redirect('dashboard')
 form=RegisterForm(request.POST or None)
 if request.method=='POST' and form.is_valid():
  try:
   with transaction.atomic(): user=form.save()
  except IntegrityError: form.add_error(None,'用户名或邮箱已被注册。')
  else:
   login(request,user);messages.success(request,'注册成功，请等待管理员确认部门。');return redirect('dashboard')
 return render(request,'form.html',{'form':form,'heading':'注册账号','button':'注册'})

@login_required
def profile(request):
 form=ProfileForm(request.POST or None,instance=request.user)
 if request.method=='POST' and form.is_valid():
  try:
   with transaction.atomic(): form.save()
  except IntegrityError: form.add_error('email','邮箱已存在，请使用其他邮箱。')
  else:
   messages.success(request,'个人信息已保存。');return redirect('profile')
 return render(request,'form.html',{'form':form,'heading':'个人信息','button':'保存','extra':'部门及角色由管理员确认和授予。'})

@login_required
def password(request):
 form=PasswordChangeForm(request.user,request.POST or None)
 if request.method=='POST' and form.is_valid():
  u=form.save();update_session_auth_hash(request,u);messages.success(request,'密码已更新。');return redirect('profile')
 return render(request,'form.html',{'form':form,'heading':'修改密码','button':'保存'})

@login_required
def dashboard(request):
 mine=Application.objects.filter(applicant=request.user)
 counts=[{'label':label,'value':mine.filter(status=state).count()} for state,label in Application.STATES]
 tasks=ApprovalNode.objects.filter(assignee=request.user,status='PENDING',application__status='IN_REVIEW').select_related('application')
 return render(request,'dashboard.html',{'counts':counts,'tasks':tasks[:5],'task_count':tasks.count(),'recent':mine[:5]})

def filter_applications(qs,params):
 for key,field in [('kind','kind'),('status','status')]:
  if params.get(key): qs=qs.filter(**{field:params[key]})
 if params.get('q'): qs=qs.filter(Q(title__icontains=params['q'])|Q(number__icontains=params['q']))
 for key,op in [('start','gte'),('end','lt')]:
  if params.get(key):
   try:
    dt=datetime.strptime(params[key],'%Y-%m-%d')
    if key=='end': dt+=timedelta(days=1)
    qs=qs.filter(**{'submitted_at__'+op:timezone.make_aware(dt)})
   except ValueError: raise BusinessError('筛选日期无效。')
 return qs

@login_required
def applications(request):
 qs=visible_applications(request.user) if request.GET.get('scope')=='authorized' else Application.objects.filter(applicant=request.user)
 try: qs=filter_applications(qs,request.GET)
 except BusinessError as e: messages.error(request,e.message);qs=qs.none()
 page=Paginator(qs.select_related('applicant','department'),20).get_page(request.GET.get('page'))
 query=request.GET.copy();query.pop('page',None)
 return render(request,'applications.html',{'page':page,'types':Application.TYPES,'states':Application.STATES,'query':query.urlencode()})

@login_required
def create(request,kind):
 if kind not in dict(Application.TYPES): return HttpResponse('业务不存在。',status=404)
 if not can_apply(request.user):
  messages.error(request,'请先由管理员确认部门；所属部门必须为启用状态。');return redirect('dashboard')
 if request.method=='POST':
  with transaction.atomic():
   app=Application.objects.create(kind=kind,applicant=request.user,department=request.user.department)
   app.number=f'AP{timezone.localdate():%Y%m%d}-{app.id:06d}';app.save()
  return redirect('edit',pk=app.id)
 return render(request,'confirm.html',{'heading':'新建'+dict(Application.TYPES)[kind],'text':'创建一份草稿，填写后可以保存或提交。','button':'创建草稿'})

@login_required
def edit(request,pk):
 app=get_object_or_404(Application,pk=pk,applicant=request.user)
 if app.status!='DRAFT': return HttpResponse('只能编辑草稿。',status=409)
 status=200
 if request.method=='POST':
  try:
   payload=json.loads(request.POST.get('payload','{}'))
   payload=clean_payload(app.kind,payload)
   title=request.POST.get('title','').strip();note=request.POST.get('note','')
   if len(title)>160 or len(note)>5000 or len(json.dumps(payload))>150000: raise BusinessError('表单内容过长。')
   related=None
   if app.kind=='reimbursement' and request.POST.get('related'):
    related=get_object_or_404(Application,pk=request.POST['related'],applicant=request.user,status='APPROVED',kind__in=['purchase','travel'])
   with transaction.atomic():
    locked=Application.objects.select_for_update().get(pk=app.pk)
    if locked.status!='DRAFT' or str(locked.version)!=request.POST.get('version'): raise BusinessError('草稿已变化，请刷新。',409)
    locked.payload=payload;locked.title=title;locked.note=note;locked.related=related;locked.version+=1;locked.save()
   messages.success(request,'草稿已保存。');return redirect('detail' if request.POST.get('next')=='detail' else 'edit',pk=app.id)
  except (ValueError,TypeError): messages.error(request,'表单数据无效。');status=400
  except BusinessError as e: messages.error(request,e.message);status=e.status
  # 校验失败仍显示刚才输入的数据。
  if isinstance(locals().get('payload'),dict):
   try: app.payload=clean_payload(app.kind,payload)
   except BusinessError: pass
  if 'related' in locals(): app.related=related
  app.title=request.POST.get('title','');app.note=request.POST.get('note','')
 return render(request,'edit.html',{'app':app,'related_options':Application.objects.filter(applicant=request.user,status='APPROVED',kind__in=['purchase','travel']),'categories':ExpenseItem.CATEGORIES},status=status)

@login_required
def detail(request, pk, *, error='', opinion='', status=200):
    app = get_object_or_404(visible_applications(request.user), pk=pk)
    current = app.nodes.filter(status='PENDING').first()
    can_approve = (app.status == 'IN_REVIEW' and current and request.user.confirmed
                   and current.assignee_id == request.user.pk and app.applicant_id != request.user.pk)
    visible = visible_applications(request.user)
    source = visible.filter(pk=app.source_id).first() if app.source_id else None
    related = visible.filter(pk=app.related_id).first() if app.related_id else None
    return render(request, 'detail.html', {
        **business_preview(app), 'app': app, 'current': current, 'can_approve': bool(can_approve),
        'action_key': uuid.uuid4().hex, 'source': source, 'related': related,
        'records': app.records.select_related('node__application').order_by('version'),
        'attachments': app.attachments.select_related('uploader'),
        'action_error': error, 'previous_opinion': opinion,
    }, status=status)


@login_required
@require_POST
def action(request, pk, action):
    get_object_or_404(visible_applications(request.user), pk=pk)
    opinion = request.POST.get('opinion', '').strip()
    key = request.POST.get('action_key') or request.headers.get('X-Action-Key', '')
    try:
        node = request.POST.get('node')
        if node and (not node.isascii() or not node.isdigit() or len(node) > 19):
            raise BusinessError('节点编号无效。')
        result = transition(pk, request.user, action, request.POST.get('version'), key,
                            opinion, int(node) if node else None)
    except (BusinessError, IntegrityError) as exc:
        if isinstance(exc, IntegrityError):
            exc = BusinessError('数据冲突，请核对最新状态。', 409)
        if exc.status in (403, 409):
            Audit.objects.create(actor=request.user, action='审批操作未执行', target=str(pk),
                                 detail={'action': action, 'status': exc.status, 'reason': exc.message})
        return detail(request, pk, error=exc.message, opinion=opinion, status=exc.status)
    messages.success(request, f'{result.action_label}操作成功，处理结果为{result.result_label}。')
    return redirect('detail', pk=pk)


@login_required
@require_POST
def copy_application(request,pk):
 old=get_object_or_404(Application,pk=pk,applicant=request.user,status__in=['REJECTED','WITHDRAWN'])
 if not can_apply(request.user): return HttpResponse('部门未确认或所属部门已停用。',status=403)
 payload=json.loads(json.dumps(old.payload))
 for row in payload.get('items',[])+payload.get('quotes',[]): row['files']=[]
 app=Application.objects.create(kind=old.kind,title=old.title,note=old.note,payload=payload,applicant=request.user,department=request.user.department,source=old,related=old.related)
 app.number=f'AP{timezone.localdate():%Y%m%d}-{app.id:06d}';app.save()
 messages.info(request,'已复制为新草稿。原记录不变，票据请重新上传。');return redirect('edit',pk=app.id)

@login_required
@require_POST
def delete_application(request,pk):
 with transaction.atomic():
  app=get_object_or_404(Application.objects.select_for_update(),pk=pk,applicant=request.user,status='DRAFT')
  app.delete()
 messages.success(request,'草稿已删除。');return redirect('applications')

@login_required
def tasks(request,done=False):
 qs=ApprovalNode.objects.filter(assignee=request.user,status__in=['APPROVED','REJECTED'] if done else ['PENDING']).select_related('application','application__applicant')
 if not done: qs=qs.filter(application__status='IN_REVIEW')
 page=Paginator(qs.order_by('-finished_at' if done else '-application__submitted_at','-id'),20).get_page(request.GET.get('page'))
 return render(request,'tasks.html',{'page':page,'done':done})

@login_required
@require_POST
def upload(request,pk):
 app=get_object_or_404(Application,pk=pk,applicant=request.user,status='DRAFT')
 f=request.FILES.get('file')
 if not f or f.size>10*1024*1024: return JsonResponse({'error':'文件不能为空，单文件最多10MiB。'},status=400)
 suffix=Path(f.name).suffix.lower();head=f.read(8);f.seek(0)
 try:
  if suffix in ['.jpg','.jpeg','.png']:
   image=Image.open(f);image.verify();f.seek(0)
   if (suffix=='.png' and image.format!='PNG') or (suffix in ['.jpg','.jpeg'] and image.format!='JPEG'): raise ValueError()
   mime='image/png' if suffix=='.png' else 'image/jpeg'
  elif suffix=='.pdf' and head.startswith(b'%PDF-'): mime='application/pdf'
  else: raise ValueError()
 except Exception: return JsonResponse({'error':'只接受内容真实的JPEG、PNG、PDF。'},status=400)
 digest=hashlib.sha256()
 for chunk in f.chunks(): digest.update(chunk)
 f.seek(0)
 with transaction.atomic():
  app=Application.objects.select_for_update().get(pk=pk)
  if app.status!='DRAFT': return JsonResponse({'error':'状态已变化。'},status=409)
  total=app.attachments.aggregate(total=Sum('size'))['total'] or 0
  if app.attachments.count()>=20 or total+f.size>50*1024*1024: return JsonResponse({'error':'每申请最多20个文件，合计50MiB。'},status=400)
  original=Path(f.name.replace('\\','/')).name[:255]
  f.name=uuid.uuid4().hex+suffix
  a=Attachment.objects.create(application=app,uploader=request.user,file=f,original_name=original,mime=mime,size=f.size,sha256=digest.hexdigest())
 return JsonResponse({'id':a.id,'name':a.original_name})

@login_required
def download(request,pk,preview=False):
 a=get_object_or_404(Attachment,pk=pk)
 if not visible_applications(request.user).filter(pk=a.application_id).exists(): return HttpResponse('附件不存在。',status=404)
 try: response=FileResponse(a.file.open('rb'),as_attachment=not preview,filename=a.original_name,content_type=a.mime)
 except FileNotFoundError: return HttpResponse('文件已丢失，请联系管理员恢复备份。',status=404)
 response['X-Content-Type-Options']='nosniff';response['Cache-Control']='private, no-store'
 return response

@login_required
@require_POST
def delete_file(request,pk):
 with transaction.atomic():
  a=get_object_or_404(Attachment,pk=pk,application__applicant=request.user)
  app=Application.objects.select_for_update().get(pk=a.application_id)
  if app.status!='DRAFT': return HttpResponse('提交后不能删除附件。',status=409)
  # 文件引用随草稿保存校验，物理文件由清理命令处理。
  a.delete()
 return redirect('edit',pk=app.id)

@login_required
def notifications(request):
    qs = Notification.objects.filter(recipient=request.user)
    if request.method == 'POST':
        if request.POST.get('scope') != 'all':
            value = request.POST.get('id', '')
            if not value.isascii() or not value.isdigit() or len(value) > 19 or not 0 < int(value) < 2**63:
                return HttpResponse('通知编号无效。', status=400)
            qs = qs.filter(pk=int(value))
        qs.filter(read_at__isnull=True).update(read_at=timezone.now())
        return redirect('notifications')
    return render(request, 'notifications.html', {'page': Paginator(qs, 20).get_page(request.GET.get('page'))})


@login_required
def poll(request):
    try:
        after = int(request.GET.get('after', 0))
        if not 0 <= after < 2**63:
            raise ValueError
    except ValueError:
        return JsonResponse({'error': '游标无效。'}, status=400)
    qs = Notification.objects.filter(recipient=request.user)
    newer = qs.filter(id__gt=after) if after else qs
    rows = list(newer.order_by('id').values('id', 'title', 'application_id')[:50])
    return JsonResponse({'unread': qs.filter(read_at__isnull=True).count(), 'rows': rows,
                         'cursor': rows[-1]['id'] if rows else after, 'user_id': request.user.pk})


@login_required
def statistics(request):
 qs=visible_applications(request.user).exclude(status='DRAFT')
 try: qs=filter_applications(qs,request.GET)
 except BusinessError as e: messages.error(request,e.message);qs=qs.none()
 total=qs.count();states=[]
 for state,label in Application.STATES[1:]:
  count=qs.filter(status=state).count();states.append({'label':label,'count':count,'width':int(100*count/total) if total else 0})
 amounts=[{'name':label,'amount':qs.filter(kind=kind,status='APPROVED').aggregate(value=Sum('amount'))['value'] or Decimal(0)} for kind,label in Application.TYPES]
 return render(request,'statistics.html',{'total':total,'states':states,'amounts':amounts})

def user_access_snapshot(user):
 return {
  'department':user.department_id, 'confirmed':user.confirmed,
  'manager':user.manager, 'active':user.is_active,
  'roles':list(user.roles.order_by('id').values_list('code',flat=True)),
 }


def validate_management_form(form_class, data):
 form=form_class(data)
 if not form.is_valid():
  errors=[]
  for field, messages_list in form.errors.items():
   label=form.fields[field].label if field in form.fields else '表单'
   errors.append(str(label)+'：'+'；'.join(messages_list))
  raise BusinessError(' '.join(errors))
 return form.cleaned_data


@manager_required
def management(request):
 error=''
 status=200
 if request.method=='POST':
  try:
   with transaction.atomic():
    op=request.POST.get('op')
    if op=='user':
     data=validate_management_form(UserAccessForm,request.POST)
     user=User.objects.select_for_update().get(pk=data['user'].pk)
     before=user_access_snapshot(user)
     if user.pk==request.user.pk and (not data['manager'] or not data['active'] or not data['confirmed']):
      raise BusinessError('不能停用自己、取消本人部门确认或移除自己的管理权限。')
     user.department=data['department'];user.confirmed=data['confirmed']
     user.manager=data['manager'];user.is_active=data['active']
     user.save(update_fields=['department','confirmed','manager','is_active'])
     user.roles.set(data['roles'])
     target=f'user:{user.pk}'
     detail={'before':before,'after':user_access_snapshot(user)}
    elif op=='department':
     data=validate_management_form(DepartmentForm,request.POST)
     department,created=Department.objects.get_or_create(name=data['name'])
     if not created: raise BusinessError('部门名称已存在。')
     target=f'department:{department.pk}';detail={'name':department.name,'active':True}
    elif op=='department_state':
     data=validate_management_form(DepartmentStateForm,request.POST)
     department=Department.objects.select_for_update().get(pk=data['department'].pk)
     before=department.active;department.active=data['active'];department.save(update_fields=['active'])
     target=f'department:{department.pk}'
     detail={'name':department.name,'before':{'active':before},'after':{'active':department.active}}
    elif op=='assignment':
     data=validate_management_form(AssignmentForm,request.POST)
     department=data['department'] if data['purpose']=='head' else None
     # 锁定同一职责的参照记录，避免同一管理页面的重复配置。
     if department: Department.objects.select_for_update().get(pk=department.pk)
     else: Role.objects.select_for_update().get(code=data['purpose'])
     rows=ApproverAssignment.objects.filter(purpose=data['purpose'],department=department)
     if rows.count()>1: raise BusinessError('审批人员配置重复，请先检查数据。')
     before=list(rows.values('primary_id','alternate_id'))
     assignment,_=ApproverAssignment.objects.update_or_create(
      purpose=data['purpose'],department=department,
      defaults={'primary':data['primary'],'alternate':data['alternate']},
     )
     target=f'assignment:{assignment.pk}'
     detail={'before':before,'primary':assignment.primary_id,'alternate':assignment.alternate_id}
    elif op=='grant':
     data=validate_management_form(GrantForm,request.POST)
     user=User.objects.select_for_update().get(pk=data['user'].pk)
     department=None if data['enterprise'] else data['department']
     grant,created=DataGrant.objects.get_or_create(user=user,department=department,enterprise=data['enterprise'])
     target=f'user:{user.pk}'
     detail={'department':grant.department_id,'enterprise':grant.enterprise,'created':created}
    elif op=='revoke':
     try: grant_id=int(request.POST.get('grant',''))
     except (ValueError,TypeError): raise BusinessError('查询授权编号无效。')
     grant=get_object_or_404(DataGrant,pk=grant_id)
     User.objects.select_for_update().get(pk=grant.user_id)
     target=f'user:{grant.user_id}'
     detail={'department':grant.department_id,'enterprise':grant.enterprise}
     grant.delete()
    elif op=='threshold':
     value=str(money(request.POST.get('value'),'高金额阈值',True))
     old=SystemSetting.objects.filter(key='threshold').values_list('value',flat=True).first()
     SystemSetting.objects.update_or_create(key='threshold',defaults={'value':value})
     target='threshold';detail={'before':old,'after':value}
    else: raise BusinessError('管理操作不存在。')
    Audit.objects.create(actor=request.user,action=op,target=target,detail=detail)
   messages.success(request,'管理配置已保存并记录审计。')
   return redirect('management')
  except (BusinessError,IntegrityError,ValueError) as exc:
   error=exc.message if isinstance(exc,BusinessError) else '输入无效或记录重复。'
   status=400
 return render(request,'management.html',{
  'error':error,
  'users':User.objects.select_related('department','requested_department').prefetch_related('roles').order_by('id'),
  'departments':Department.objects.all(), 'roles':Role.objects.all(),
  'assignments':ApproverAssignment.objects.select_related('department','primary','alternate'),
  'grants':DataGrant.objects.select_related('user','department'),
  'audits':Audit.objects.select_related('actor')[:30],
  'threshold':SystemSetting.objects.filter(key='threshold').first(),
 },status=status)

@login_required
def independent_module(request):
 return render(request,'independent.html')
