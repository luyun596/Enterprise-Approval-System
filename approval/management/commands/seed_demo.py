import os
from django.core.management.base import BaseCommand,CommandError
from django.db import transaction
from approval.models import *

class Command(BaseCommand):
 help='初始化课程演示账号与部门，可重复运行；不覆盖已存在账号的密码和授权。'
 @transaction.atomic
 def handle(self,*args,**kwargs):
  password=os.getenv('DEMO_PASSWORD')
  if not password or len(password)<8: raise CommandError('请先设置至少8位的DEMO_PASSWORD环境变量。')
  departments={n:Department.objects.get_or_create(name=n)[0] for n in ['研发部','市场部','财务部']}
  roles={code:Role.objects.get_or_create(code=code,defaults={'name':name})[0] for code,name in [('employee','普通员工'),('head','部门负责人'),('finance','财务审批人'),('leader','企业负责人'),('admin','系统管理员')]}
  users={}
  created_users=set()
  for username,name,dept,role in [('employee','研发员工','研发部','employee'),('market','市场员工','市场部','employee'),('head_rd','研发负责人','研发部','head'),('head_market','市场负责人','市场部','head'),('head_finance','财务部负责人','财务部','head'),('finance','财务审批人','财务部','finance'),('leader','企业负责人','研发部','leader'),('alternate','替代审批人','研发部','head'),('admin','系统管理员','研发部','admin')]:
   user,created=User.objects.get_or_create(username=username,defaults={'name':name,'email':username+'@example.test','department':departments[dept],'confirmed':True,'manager':role=='admin'})
   if created:
    user.set_password(password);user.save();user.roles.add(roles[role]);created_users.add(username)
   users[username]=user
  for dept,username in [('研发部','head_rd'),('市场部','head_market'),('财务部','head_finance')]:
   ApproverAssignment.objects.get_or_create(purpose='head',department=departments[dept],defaults={'primary':users[username],'alternate':users['alternate']})
   if username in created_users:
    DataGrant.objects.get_or_create(user=users[username],department=departments[dept],enterprise=False)
  for purpose,username in [('finance','finance'),('leader','leader')]:
   ApproverAssignment.objects.get_or_create(purpose=purpose,department=None,defaults={'primary':users[username],'alternate':users['alternate']})
  SystemSetting.objects.get_or_create(key='threshold',defaults={'value':'10000.00'})
  self.stdout.write(self.style.SUCCESS('演示账号和三部门初始化完成；未创建自定义流程。'))
