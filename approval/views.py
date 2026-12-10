import hashlib, json, uuid
from datetime import datetime, timedelta
from pathlib import Path
from functools import wraps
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
from .forms import RegisterForm, ProfileForm
from .services import visible_applications, transition, BusinessError, money

def manager_required(fn):
 @login_required
 @wraps(fn)
 def wrapped(request,*args,**kwargs):
  if not request.user.manager: return HttpResponse('没有系统管理权限。',status=403)
  return fn(request,*args,**kwargs)
 return wrapped

def register(request):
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
  form.save();messages.success(request,'个人信息已保存。');return redirect('profile')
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
 if not request.user.confirmed or not request.user.department_id:
  messages.error(request,'管理员确认部门后才可新建申请。');return redirect('dashboard')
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
   if not isinstance(payload,dict): raise BusinessError('表单格式错误。')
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
  if isinstance(locals().get('payload'),dict): app.payload=payload
  app.title=request.POST.get('title','');app.note=request.POST.get('note','')
 return render(request,'edit.html',{'app':app,'related_options':Application.objects.filter(applicant=request.user,status='APPROVED',kind__in=['purchase','travel']),'categories':ExpenseItem.CATEGORIES},status=status)

@login_required
def detail(request,pk):
 app=get_object_or_404(visible_applications(request.user),pk=pk)
 current=app.nodes.filter(status='PENDING').select_related('assignee').first()
 source=app.source if app.source_id and visible_applications(request.user).filter(pk=app.source_id).exists() else None
 related=app.related if app.related_id and visible_applications(request.user).filter(pk=app.related_id).exists() else None
 return render(request,'detail.html',{'app':app,'current':current,'can_approve':bool(current and current.assignee_id==request.user.id and app.applicant_id!=request.user.id),'action_key':uuid.uuid4().hex,'source':source,'related':related,'records':app.records.select_related('actor','node'),'attachments':app.attachments.select_related('uploader'),'payload':app.snapshot.get('payload',app.payload)})

@login_required
@require_POST
def action(request,pk,action):
 get_object_or_404(visible_applications(request.user),pk=pk)
 try:
  node_id=request.POST.get('node')
  node_id=int(node_id) if node_id else None
  transition(pk,request.user,action,request.POST.get('version'),request.POST.get('action_key',''),request.POST.get('opinion','').strip(),node_id)
 except (ValueError,TypeError): return HttpResponse('节点编号无效。',status=400)
 except BusinessError as e:
  messages.error(request,e.message)
  return render(request,'error.html',{'error':e.message,'back':f'/applications/{pk}/'},status=e.status)
 except IntegrityError:
  return render(request,'error.html',{'error':'操作已处理，请刷新状态。','back':f'/applications/{pk}/'},status=409)
 messages.success(request,'操作成功。');return redirect('detail',pk=pk)

@login_required
@require_POST
def copy_application(request,pk):
 old=get_object_or_404(Application,pk=pk,applicant=request.user,status__in=['REJECTED','WITHDRAWN'])
 if not request.user.confirmed or not request.user.department_id: return HttpResponse('部门未确认。',status=403)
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
 page=Paginator(qs.order_by('-application__submitted_at'),20).get_page(request.GET.get('page'))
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
 if request.method=='POST':
  qs=Notification.objects.filter(recipient=request.user)
  if request.POST.get('id'): qs=qs.filter(id=request.POST['id'])
  qs.filter(read_at__isnull=True).update(read_at=timezone.now())
  return redirect('notifications')
 return render(request,'notifications.html',{'page':Paginator(Notification.objects.filter(recipient=request.user),20).get_page(request.GET.get('page'))})

@login_required
def poll(request):
 try: after=max(0,int(request.GET.get('after',0)))
 except ValueError: return JsonResponse({'error':'游标无效。'},status=400)
 qs=Notification.objects.filter(recipient=request.user)
 rows=list(qs.filter(id__gt=after).order_by('id').values('id','title','application_id')[:50])
 return JsonResponse({'unread':qs.filter(read_at__isnull=True).count(),'rows':rows,'cursor':rows[-1]['id'] if rows else after})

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

@manager_required
def management(request):
 error=''
 if request.method=='POST':
  try:
   with transaction.atomic():
    op=request.POST.get('op');detail={}
    if op=='user':
     u=get_object_or_404(User,pk=request.POST.get('user'))
     dept=get_object_or_404(Department,pk=request.POST.get('department'),active=True)
     detail={'before':{'department':u.department_id,'confirmed':u.confirmed,'manager':u.manager,'active':u.is_active,'roles':list(u.roles.values_list('code',flat=True))}}
     u.department=dept;u.confirmed=request.POST.get('confirmed')=='on';u.manager=request.POST.get('manager')=='on';u.is_active=request.POST.get('active')=='on'
     if u.pk==request.user.pk and (not u.manager or not u.is_active): raise BusinessError('不能停用自己或移除自己的管理权限。')
     u.save();u.roles.set(Role.objects.filter(pk__in=request.POST.getlist('roles')))
     detail['after']={'department':u.department_id,'confirmed':u.confirmed,'manager':u.manager,'active':u.is_active,'roles':list(u.roles.values_list('code',flat=True))};target=f'user:{u.pk}'
    elif op=='department':
     name=request.POST.get('name','').strip()
     if not name or len(name)>80: raise BusinessError('部门名称必填，最多80字。')
     dept,_=Department.objects.get_or_create(name=name);target=f'department:{dept.pk}';detail={'name':name}
    elif op=='assignment':
     purpose=request.POST.get('purpose')
     if purpose not in dict(ApproverAssignment.PURPOSES): raise BusinessError('职责无效。')
     dept=get_object_or_404(Department,pk=request.POST.get('department')) if purpose=='head' else None
     u=get_object_or_404(User,pk=request.POST.get('primary'),is_active=True,confirmed=True)
     alt=get_object_or_404(User,pk=request.POST['alternate'],is_active=True,confirmed=True) if request.POST.get('alternate') else None
     rows=ApproverAssignment.objects.filter(purpose=purpose,department=dept)
     if rows.count()>1: raise BusinessError('配置重复，请先检查数据库。')
     before=list(rows.values('primary_id','alternate_id'))
     assignment,_=ApproverAssignment.objects.update_or_create(purpose=purpose,department=dept,defaults={'primary':u,'alternate':alt})
     target=f'assignment:{assignment.pk}';detail={'before':before,'primary':u.id,'alternate':alt.id if alt else None}
    elif op=='grant':
     u=get_object_or_404(User,pk=request.POST.get('user'))
     enterprise=request.POST.get('enterprise')=='on'
     dept=None if enterprise else get_object_or_404(Department,pk=request.POST.get('department'))
     DataGrant.objects.get_or_create(user=u,department=dept,enterprise=enterprise);target=f'user:{u.pk}';detail={'department':dept.id if dept else None,'enterprise':enterprise}
    elif op=='revoke':
     g=get_object_or_404(DataGrant,pk=request.POST.get('grant'));target=f'user:{g.user_id}';detail={'department':g.department_id,'enterprise':g.enterprise};g.delete()
    elif op=='threshold':
     value=str(money(request.POST.get('value'),'高金额阈值',True));old=SystemSetting.objects.filter(key='threshold').values_list('value',flat=True).first()
     SystemSetting.objects.update_or_create(key='threshold',defaults={'value':value});target='threshold';detail={'before':old,'after':value}
    else: raise BusinessError('管理操作不存在。')
    Audit.objects.create(actor=request.user,action=op,target=target,detail=detail)
   messages.success(request,'管理配置已保存并记录审计。');return redirect('management')
  except (BusinessError,IntegrityError,ValueError) as e: error=e.message if isinstance(e,BusinessError) else '输入无效或记录重复。'
 return render(request,'management.html',{'error':error,'users':User.objects.select_related('department','requested_department').prefetch_related('roles').order_by('id'),'departments':Department.objects.all(),'roles':Role.objects.all(),'assignments':ApproverAssignment.objects.select_related('department','primary','alternate'),'grants':DataGrant.objects.select_related('user','department'),'audits':Audit.objects.select_related('actor')[:30],'threshold':SystemSetting.objects.filter(key='threshold').first()})

@login_required
def independent_module(request):
 return render(request,'independent.html')
