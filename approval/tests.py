import io
from PIL import Image
import os, tempfile, shutil, base64, uuid
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase, TransactionTestCase, override_settings
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.utils import timezone
from .models import *
from .services import transition, BusinessError, visible_applications

class Fixtures:
 def setup_demo(self):
  with patch.dict(os.environ,{'DEMO_PASSWORD':'Course2026!'}): call_command('seed_demo',verbosity=0)
  self.employee=User.objects.get(username='employee');self.head=User.objects.get(username='head_rd');self.finance=User.objects.get(username='finance');self.leader=User.objects.get(username='leader');self.admin=User.objects.get(username='admin');self.market=User.objects.get(username='market')
 def app(self,kind='travel',payload=None,user=None):
  user=user or self.employee
  if payload is None:
   payload={'origin':'杭州','destination':'上海','start_at':'2026-11-23T09:00','end_at':'2026-11-25T18:00','purpose':'项目交流','transport':'高铁','budget':'1000.00'}
  a=Application.objects.create(kind=kind,title='测试申请',applicant=user,department=user.department,payload=payload);a.number='TEST-'+str(a.pk);a.save();return a
 def act(self,a,user,action,opinion='',key=None,version=None,node=None):
  a.refresh_from_db()
  if node is None:
   n=a.nodes.filter(status='PENDING').first();node=n.id if n else None
  return transition(a.id,user,action,a.version if version is None else version,key or uuid.uuid4().hex,opinion,node)
 def purchase(self):
  return {'reason':'设备采购','expected_date':'2026-12-01','budget':'5000.00','selection_reason':'最低报价','items':[{'name':'显示器','spec':'24英寸','quantity':'2','unit':'台','unit_price':'1800.00'},{'name':'支架','quantity':'2','unit':'套','unit_price':'150.00'}],'quotes':[{'supplier':'甲','quoted_date':'2026-11-20','amount':'3900.00','basis':'电话报价','selected':True},{'supplier':'乙','quoted_date':'2026-11-20','amount':'4100.00','basis':'报价单'}]}
 def reimbursement(self,rows=None):
  return {'description':'费用报销','independent_reason':'项目办公支出','items':rows or [{'category':'交通','occurred_on':'2026-11-20','purpose':'市内交通','amount':'0.10','no_receipt':True,'no_receipt_reason':'公交无票'},{'category':'餐饮','occurred_on':'2026-11-20','purpose':'加班餐','amount':'0.20','no_receipt':True,'no_receipt_reason':'未取得发票'}]}

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class BusinessTests(Fixtures,TestCase):
 def setUp(self):
  self.setup_demo();self.media=tempfile.mkdtemp();self.override=override_settings(MEDIA_ROOT=self.media);self.override.enable();self.addCleanup(self.override.disable);self.addCleanup(shutil.rmtree,self.media)
 def test_initialization_repeat_preserves_password(self):
  count=User.objects.count();password=self.employee.password
  with patch.dict(os.environ,{'DEMO_PASSWORD':'Another2026!'}):call_command('seed_demo',verbosity=0)
  self.employee.refresh_from_db();self.assertEqual(User.objects.count(),count);self.assertEqual(self.employee.password,password)
 def test_registration_no_privilege(self):
  r=self.client.post('/accounts/register/',{'username':'newuser','name':'新员工','email':'NEW@EXAMPLE.TEST','requested_department':self.employee.department_id,'password1':'Password2026!','password2':'Password2026!','manager':'on','confirmed':'on'})
  self.assertEqual(r.status_code,302);u=User.objects.get(username='newuser');self.assertFalse(u.manager);self.assertFalse(u.confirmed);self.assertIsNone(u.department);self.assertTrue(u.check_password('Password2026!'));self.assertEqual(u.email,'new@example.test')
 def test_duplicate_email_and_short_password(self):
  from .forms import RegisterForm
  d={'username':'unique','name':'新员工','email':self.employee.email.upper(),'requested_department':self.employee.department_id,'password1':'abc','password2':'abc'}
  f=RegisterForm(d);self.assertFalse(f.is_valid());self.assertIn('email',f.errors);self.assertIn('password2',f.errors)
 def test_three_day_travel_and_route(self):
  a=self.app();self.act(a,self.employee,'submit');a.refresh_from_db();self.assertEqual(a.payload['days'],3);self.assertEqual(a.amount,Decimal('1000.00'));self.assertEqual(a.nodes.count(),2);self.assertEqual(a.nodes.filter(status='PENDING').count(),1)
 def test_bad_travel_time_rolls_back(self):
  a=self.app();a.payload['end_at']='2026-11-22T08:00';a.save()
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
  a.refresh_from_db();self.assertEqual(a.status,'DRAFT');self.assertEqual(a.nodes.count(),0);self.assertEqual(a.records.count(),0);self.assertEqual(Notification.objects.count(),0)
 def test_negative_and_zero_budget(self):
  a=self.app();a.payload['budget']='-1';a.save()
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
  a.payload['budget']='0';a.save()
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_threshold_boundaries(self):
  for amount,count in [('9999.99',2),('10000.00',3),('10000.01',3)]:
   a=self.app();a.payload['budget']=amount;a.save();self.act(a,self.employee,'submit');self.assertEqual(a.nodes.count(),count)
 def test_purchase_and_supplier_comparison(self):
  a=self.app('purchase',self.purchase());self.act(a,self.employee,'submit');a.refresh_from_db();self.assertEqual(a.amount,Decimal('3900.00'));self.assertEqual(a.purchase_items.count(),2);self.assertEqual(a.quotes.count(),2)
 def test_non_lowest_requires_reason(self):
  d=self.purchase();d['quotes'][0]['selected']=False;d['quotes'][1]['selected']=True;a=self.app('purchase',d)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
  self.assertEqual(a.purchase_items.count(),0)
  a.payload['non_lowest_reason']='更长保修';a.save();self.act(a,self.employee,'submit')
 def test_single_source_requires_reason(self):
  d=self.purchase();d['quotes']=d['quotes'][:1];a=self.app('purchase',d)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
  a.payload['single_source_reason']='原厂兼容设备';a.save();self.act(a,self.employee,'submit')
 def test_duplicate_supplier(self):
  d=self.purchase();d['quotes'][1]['supplier']='甲';a=self.app('purchase',d)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_expense_precision(self):
  a=self.app('reimbursement',self.reimbursement());self.act(a,self.employee,'submit');a.refresh_from_db();self.assertEqual(a.amount,Decimal('0.30'));self.assertEqual(a.expenses.count(),2)
 def test_bad_expense_money(self):
  for amount in ['0','-0.01','0.001','NaN','Infinity','1000000000000']:
   d=self.reimbursement();d['items'][0]['amount']=amount;a=self.app('reimbursement',d)
   with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_receipt_exception_required(self):
  d=self.reimbursement();d['items'][0]['no_receipt_reason']='';a=self.app('reimbursement',d)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_receipt_required_when_not_exempt(self):
  d=self.reimbursement();d['items'][0]['no_receipt']=False;a=self.app('reimbursement',d)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_self_approval_resolves_alternate(self):
  a=self.app(user=self.head);self.act(a,self.head,'submit');self.assertNotEqual(a.nodes.first().assignee_id,self.head.id)
 def test_self_approval_without_alternate_blocked(self):
  ApproverAssignment.objects.filter(purpose='head',department=self.head.department).update(alternate=None)
  a=self.app(user=self.head)
  with self.assertRaises(BusinessError):self.act(a,self.head,'submit')
 def test_non_current_and_other_user_cannot_approve(self):
  a=self.app();self.act(a,self.employee,'submit');last=a.nodes.last()
  with self.assertRaises(BusinessError):self.act(a,self.finance,'approve',node=last.id)
  with self.assertRaises(BusinessError):self.act(a,self.market,'approve')
 def test_reject_requires_reason_and_ends_route(self):
  a=self.app();self.act(a,self.employee,'submit')
  with self.assertRaises(BusinessError):self.act(a,self.head,'reject')
  self.act(a,self.head,'reject','预算不足');a.refresh_from_db();self.assertEqual(a.status,'REJECTED');self.assertFalse(a.nodes.filter(status__in=['PENDING','WAITING']).exists())
 def test_sequential_approval_and_frozen_snapshot(self):
  a=self.app();self.act(a,self.employee,'submit');a.refresh_from_db();snap=a.snapshot
  ApproverAssignment.objects.filter(purpose='finance').update(primary=self.leader)
  SystemSetting.objects.filter(key='threshold').update(value='500.00')
  self.act(a,self.head,'approve');self.act(a,self.finance,'approve');a.refresh_from_db();self.assertEqual(a.status,'APPROVED');self.assertEqual(a.snapshot,snap)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'withdraw')
 def test_same_key_retries_are_idempotent(self):
  a=self.app();self.act(a,self.employee,'submit',key='submit',version=0);self.act(a,self.employee,'submit',key='submit',version=0)
  self.assertEqual(a.nodes.count(),2);self.assertEqual(a.records.count(),1)
  self.act(a,self.head,'approve',key='approve',version=1,node=a.nodes.first().id)
  count=Notification.objects.count();self.act(a,self.head,'approve',key='approve',version=1,node=a.nodes.first().id)
  self.assertEqual(a.records.count(),2);self.assertEqual(Notification.objects.count(),count)
 def test_same_key_changed_payload_rejected(self):
  a=self.app();self.act(a,self.employee,'submit',key='key',version=0)
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit','changed',key='key',version=0)
 def test_stale_version_rejected(self):
  a=self.app();self.act(a,self.employee,'submit')
  with self.assertRaises(BusinessError):self.act(a,self.employee,'withdraw',version=0)
 def test_withdraw_cancels_pending_and_keeps_history(self):
  a=self.app();self.act(a,self.employee,'submit');self.act(a,self.employee,'withdraw');a.refresh_from_db();self.assertEqual(a.status,'WITHDRAWN');self.assertEqual(a.nodes.filter(status='CANCELLED').count(),2);self.assertEqual(a.records.count(),2)
 def test_copy_preserves_original(self):
  a=self.app();self.act(a,self.employee,'submit');self.act(a,self.employee,'withdraw');self.client.force_login(self.employee)
  r=self.client.post(f'/applications/{a.id}/copy/');self.assertEqual(r.status_code,302);new=Application.objects.get(source=a);self.assertEqual(new.status,'DRAFT');self.assertEqual(new.nodes.count(),0);a.refresh_from_db();self.assertEqual(a.status,'WITHDRAWN')
 def test_cross_department_and_admin_no_automatic_access(self):
  a=self.app();self.act(a,self.employee,'submit')
  for user in [self.market,self.admin]:
   self.client.force_login(user);self.assertEqual(self.client.get(f'/applications/{a.id}/').status_code,404)
  DataGrant.objects.create(user=self.admin,department=a.department);self.assertTrue(visible_applications(self.admin).filter(id=a.id).exists())
 def test_role_alone_not_data_access(self):
  self.market.roles.add(Role.objects.get(code='finance'));a=self.app();self.act(a,self.employee,'submit');self.assertFalse(visible_applications(self.market).filter(pk=a.pk).exists())
 def test_notification_ownership(self):
  a=self.app();self.act(a,self.employee,'submit');n=Notification.objects.get(recipient=self.head)
  self.client.force_login(self.market);self.client.post('/notifications/',{'id':n.id});n.refresh_from_db();self.assertIsNone(n.read_at);self.assertEqual(self.client.get('/notifications/poll/').json()['unread'],0)
 def test_approved_own_related_only(self):
  travel=self.app();self.act(travel,self.employee,'submit');self.act(travel,self.head,'approve');self.act(travel,self.finance,'approve')
  a=self.app('reimbursement',self.reimbursement());a.related=travel;a.save();self.act(a,self.employee,'submit')
  b=self.app('reimbursement',self.reimbursement(),self.market);b.related=travel;b.save()
  with self.assertRaises(BusinessError):self.act(b,self.market,'submit')
 def upload_pdf(self,a,name='receipt.pdf',content=None):
  if content is None:
   if not hasattr(self,'pdf_bytes'):
    buffer=io.BytesIO()
    Image.new('RGB',(8,8),'white').save(buffer,format='PDF')
    self.pdf_bytes=buffer.getvalue()
   content=self.pdf_bytes
  self.client.force_login(a.applicant)
  return self.client.post(f'/applications/{a.id}/upload/',{'file':SimpleUploadedFile(name,content,content_type='application/pdf')})
 def test_upload_and_protected_preview(self):
  a=self.app();r=self.upload_pdf(a);self.assertEqual(r.status_code,200);pk=r.json()['id']
  response=self.client.get(f'/attachments/{pk}/preview/');self.assertEqual(response.status_code,200)
  self.assertEqual(b''.join(response.streaming_content),self.pdf_bytes)
  self.client.force_login(self.market);self.assertEqual(self.client.get(f'/attachments/{pk}/download/').status_code,404)
 def test_masquerading_file_rejected(self):
  a=self.app();self.assertEqual(self.upload_pdf(a,content=b'not a pdf').status_code,400);self.assertEqual(self.upload_pdf(a,name='virus.exe').status_code,400)
 def test_duplicate_receipt_file_hash_rejected(self):
  a=self.app('reimbursement',self.reimbursement());one=self.upload_pdf(a).json()['id'];two=self.upload_pdf(a).json()['id']
  for row,pk in zip(a.payload['items'],[one,two]):row['no_receipt']=False;row['files']=[pk]
  a.save()
  with self.assertRaises(BusinessError):self.act(a,self.employee,'submit')
 def test_submitted_file_immutable(self):
  a=self.app();pk=self.upload_pdf(a).json()['id'];self.act(a,self.employee,'submit');self.assertEqual(self.client.post(f'/attachments/{pk}/delete/').status_code,409)
 def test_draft_and_identity_tampering(self):
  a=self.app();self.client.force_login(self.employee)
  r=self.client.post(f'/applications/{a.id}/edit/',{'title':'保存标题','version':0,'payload':'{"budget":"50.00"}','applicant':self.market.id,'department':self.market.department_id,'amount':'90000'})
  self.assertEqual(r.status_code,302);a.refresh_from_db();self.assertEqual(a.applicant_id,self.employee.id);self.assertEqual(a.department_id,self.employee.department_id);self.assertEqual(a.amount,Decimal(0))
 def test_manager_page_and_audit(self):
  self.client.force_login(self.employee);self.assertEqual(self.client.get('/manage/').status_code,403)
  self.client.force_login(self.admin);self.assertEqual(self.client.get('/manage/').status_code,200)
  self.client.post('/manage/',{'op':'threshold','value':'12000.00'});self.assertEqual(Audit.objects.count(),1);self.assertEqual(SystemSetting.objects.get(key='threshold').value,'12000.00')
 def test_statistics_excludes_rejected_and_separates_amounts(self):
  a=self.app();self.act(a,self.employee,'submit');self.act(a,self.head,'approve');self.act(a,self.finance,'approve')
  b=self.app();self.act(b,self.employee,'submit');self.act(b,self.head,'reject','不批准')
  self.client.force_login(self.employee);r=self.client.get('/statistics/');self.assertEqual(r.status_code,200);self.assertEqual(r.context['amounts'][1]['amount'],Decimal('1000.00'))
 def test_html_escaping_and_all_pages(self):
  a=self.app();a.title='<script>alert(1)</script>';a.save();self.client.force_login(self.employee)
  r=self.client.get(f'/applications/{a.id}/');self.assertContains(r,'&lt;script&gt;');self.assertNotContains(r,'<script>alert(1)</script>')
  for p in ['/','/applications/','/tasks/','/tasks/done/','/notifications/','/statistics/','/accounts/profile/','/accounts/password/','/workflow/']:
   self.assertEqual(self.client.get(p).status_code,200)

class MySQLConcurrencyTests(Fixtures,TransactionTestCase):
 def test_approve_competes_with_withdraw(self):
  if connection.vendor!='mysql': self.skipTest('必须在MySQL上验证行锁，不以SQLite结果代替。')
  from concurrent.futures import ThreadPoolExecutor
  from threading import Barrier
  self.setup_demo();a=self.app();self.act(a,self.employee,'submit');a.refresh_from_db();version=a.version;node=a.nodes.first();barrier=Barrier(2)
  def work(user_id,action):
   connections.close_all()
   try:
    user=User.objects.get(pk=user_id);barrier.wait(timeout=10)
    transition(a.pk,user,action,version,action,node_id=node.id)
    return 'ok'
   except BusinessError: return 'conflict'
   finally: connections.close_all()
  with ThreadPoolExecutor(max_workers=2) as pool:
   f=pool.submit(work,self.head.id,'approve');g=pool.submit(work,self.employee.id,'withdraw');results=[f.result(),g.result()]
  self.assertEqual(results.count('ok'),1);a.refresh_from_db();self.assertEqual(a.records.count(),2);self.assertEqual(a.version,version+1)
