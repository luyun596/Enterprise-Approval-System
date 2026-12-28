from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models import Q

class Department(models.Model):
 name = models.CharField('部门名称',max_length=80,unique=True)
 active = models.BooleanField(default=True)
 def __str__(self): return self.name

class User(AbstractUser):
 email = models.EmailField(unique=True)
 name = models.CharField('姓名',max_length=80)
 department = models.ForeignKey(Department,on_delete=models.PROTECT,null=True,blank=True,related_name='members')
 requested_department = models.ForeignKey(Department,on_delete=models.PROTECT,null=True,blank=True,related_name='requests')
 confirmed = models.BooleanField(default=False)
 manager = models.BooleanField('系统管理权限',default=False)
 # 职务标签不直接给予业务数据查看权限，查看范围用独立授权表。
 roles = models.ManyToManyField('Role',blank=True)
 def __str__(self): return self.name or self.username

class Role(models.Model):
 code = models.CharField(max_length=30,unique=True)
 name = models.CharField(max_length=40)
 def __str__(self): return self.name

class DataGrant(models.Model):
 user = models.ForeignKey(User,on_delete=models.CASCADE)
 department = models.ForeignKey(Department,on_delete=models.PROTECT,null=True,blank=True)
 enterprise = models.BooleanField(default=False)

class ApproverAssignment(models.Model):
 PURPOSES=[('head','部门负责人'),('finance','财务审批人'),('leader','企业负责人')]
 purpose=models.CharField(max_length=20,choices=PURPOSES)
 department=models.ForeignKey(Department,on_delete=models.PROTECT,null=True,blank=True)
 primary=models.ForeignKey(User,on_delete=models.PROTECT,related_name='primary_assignments')
 alternate=models.ForeignKey(User,on_delete=models.PROTECT,null=True,blank=True,related_name='alternate_assignments')
 def __str__(self): return self.get_purpose_display()

class SystemSetting(models.Model):
 key=models.CharField(max_length=40,unique=True)
 value=models.CharField(max_length=100)

class Application(models.Model):
 TYPES=[('purchase','采购审批'),('travel','差旅申请'),('reimbursement','报销审批'),('custom','自定义审批')]
 STATES=[('DRAFT','草稿'),('IN_REVIEW','审批中'),('APPROVED','已通过'),('REJECTED','已驳回'),('WITHDRAWN','已撤回')]
 kind=models.CharField(max_length=20,choices=TYPES)
 title=models.CharField(max_length=160,blank=True)
 applicant=models.ForeignKey(User,on_delete=models.PROTECT)
 department=models.ForeignKey(Department,on_delete=models.PROTECT)
 number=models.CharField(max_length=40,unique=True,null=True)
 status=models.CharField(max_length=20,choices=STATES,default='DRAFT')
 amount=models.DecimalField(max_digits=14,decimal_places=2,default=0)
 note=models.TextField(blank=True)
 payload=models.JSONField(default=dict,blank=True)
 snapshot=models.JSONField(default=dict,blank=True)
 source=models.ForeignKey('self',on_delete=models.PROTECT,null=True,blank=True,related_name='copies')
 related=models.ForeignKey('self',on_delete=models.PROTECT,null=True,blank=True,related_name='reimbursements')
 version=models.PositiveIntegerField(default=0)
 created_at=models.DateTimeField(auto_now_add=True)
 updated_at=models.DateTimeField(auto_now=True)
 submitted_at=models.DateTimeField(null=True,blank=True)
 class Meta:
  ordering=['-updated_at']
  indexes=[models.Index(fields=['applicant','updated_at']),models.Index(fields=['department','submitted_at']),models.Index(fields=['kind','status'])]
 def __str__(self): return self.number or str(self.pk)

 @property
 def applicant_name(self):
  return self.snapshot.get('applicant') or str(self.applicant)

 @property
 def department_name(self):
  return self.snapshot.get('department') or str(self.department)

 @property
 def status_label(self):
  if self.kind == 'travel':
   return {'IN_REVIEW':'待审批', 'APPROVED':'已批准'}.get(self.status, self.get_status_display())
  return self.get_status_display()

class PurchaseItem(models.Model):
 application=models.ForeignKey(Application,on_delete=models.CASCADE,related_name='purchase_items')
 name=models.CharField(max_length=120)
 spec=models.CharField(max_length=120,blank=True)
 quantity=models.DecimalField(max_digits=12,decimal_places=3)
 unit=models.CharField(max_length=20)
 unit_price=models.DecimalField(max_digits=14,decimal_places=2)
 amount=models.DecimalField(max_digits=14,decimal_places=2)

class Quote(models.Model):
 application=models.ForeignKey(Application,on_delete=models.CASCADE,related_name='quotes')
 supplier=models.CharField(max_length=120)
 quoted_date=models.DateField()
 amount=models.DecimalField(max_digits=14,decimal_places=2)
 basis=models.TextField()
 url=models.URLField(blank=True,max_length=1000)
 selected=models.BooleanField(default=False)

class ExpenseItem(models.Model):
 CATEGORIES=[(x,x) for x in ['交通','住宿','餐饮','办公','其他']]
 application=models.ForeignKey(Application,on_delete=models.CASCADE,related_name='expenses')
 category=models.CharField(max_length=20,choices=CATEGORIES)
 occurred_on=models.DateField()
 purpose=models.CharField(max_length=300)
 amount=models.DecimalField(max_digits=14,decimal_places=2)
 no_receipt=models.BooleanField(default=False)
 no_receipt_reason=models.CharField(max_length=300,blank=True)
 receipt_number=models.CharField(max_length=100,blank=True)

class Attachment(models.Model):
 application=models.ForeignKey(Application,on_delete=models.CASCADE,related_name='attachments')
 expense=models.ForeignKey(ExpenseItem,on_delete=models.SET_NULL,null=True,blank=True,related_name='receipts')
 quote=models.ForeignKey(Quote,on_delete=models.SET_NULL,null=True,blank=True,related_name='files')
 uploader=models.ForeignKey(User,on_delete=models.PROTECT)
 file=models.FileField(upload_to='uploads/%Y/%m/')
 original_name=models.CharField(max_length=255)
 mime=models.CharField(max_length=50)
 size=models.PositiveIntegerField()
 sha256=models.CharField(max_length=64)
 created_at=models.DateTimeField(auto_now_add=True)

class ApprovalNode(models.Model):
 application=models.ForeignKey(Application,on_delete=models.PROTECT,related_name='nodes')
 order=models.PositiveIntegerField()
 name=models.CharField(max_length=80)
 assignee=models.ForeignKey(User,on_delete=models.PROTECT)
 status=models.CharField(max_length=20,default='WAITING')
 finished_at=models.DateTimeField(null=True,blank=True)
 class Meta:
  ordering=['order']
  constraints=[models.UniqueConstraint(fields=['application','order'],name='unique_node_order')]

 @property
 def assignee_name(self):
  for step in self.application.snapshot.get('route', []):
   if step['order'] == self.order and step['user_id'] == self.assignee_id:
    return step['name_snapshot']
  return str(self.assignee)

 @property
 def status_label(self):
  return {'WAITING':'未轮到', 'PENDING':'待处理', 'APPROVED':'已批准',
          'REJECTED':'已驳回', 'CANCELLED':'已取消'}.get(self.status, self.status)

class ApprovalRecord(models.Model):
 application=models.ForeignKey(Application,on_delete=models.PROTECT,related_name='records')
 node=models.OneToOneField(ApprovalNode,on_delete=models.PROTECT,null=True,blank=True)
 actor=models.ForeignKey(User,on_delete=models.PROTECT)
 action=models.CharField(max_length=30)
 opinion=models.TextField(blank=True)
 result=models.CharField(max_length=30)
 version=models.PositiveIntegerField()
 created_at=models.DateTimeField(auto_now_add=True)
 class Meta: ordering=['created_at','id']

 @property
 def actor_name(self):
  if self.node_id:
   return self.node.assignee_name
  return self.application.applicant_name

 @property
 def action_label(self):
  return {'submit':'提交', 'approve':'批准', 'reject':'驳回', 'withdraw':'撤回'}.get(self.action, self.action)

 @property
 def result_label(self):
  return dict(Application.STATES).get(self.result, self.result)

class ActionRequest(models.Model):
 application=models.ForeignKey(Application,on_delete=models.CASCADE)
 actor=models.ForeignKey(User,on_delete=models.PROTECT)
 action=models.CharField(max_length=30)
 key=models.CharField(max_length=100)
 digest=models.CharField(max_length=64)
 class Meta:
  constraints=[models.UniqueConstraint(fields=['application','actor','action','key'],name='unique_action_request')]

class Notification(models.Model):
 recipient=models.ForeignKey(User,on_delete=models.PROTECT)
 application=models.ForeignKey(Application,on_delete=models.PROTECT)
 event_key=models.CharField(max_length=100)
 title=models.CharField(max_length=200)
 created_at=models.DateTimeField(auto_now_add=True)
 read_at=models.DateTimeField(null=True,blank=True)
 class Meta:
  ordering=['-id']
  constraints=[models.UniqueConstraint(fields=['recipient','event_key'],name='unique_notification_event')]
  indexes=[models.Index(fields=['recipient','read_at'])]

class Audit(models.Model):
 actor=models.ForeignKey(User,on_delete=models.PROTECT)
 action=models.CharField(max_length=80)
 target=models.CharField(max_length=100)
 detail=models.JSONField(default=dict)
 created_at=models.DateTimeField(auto_now_add=True)
 class Meta: ordering=['-id']
