"""账号、部门确认和数据范围权限的请求测试。"""
import io
import os
from unittest.mock import patch
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import IntegrityError
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from .forms import ProfileForm
from .models import (Application, ApprovalNode, ApprovalRecord, Attachment, Audit,
                     DataGrant, Department, Role, User)
from .services import BusinessError, transition


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AccountPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict(os.environ, {'DEMO_PASSWORD': 'AccountTest2026!'}):
            call_command('seed_demo', stdout=io.StringIO())
        cls.employee = User.objects.get(username='employee')
        cls.market = User.objects.get(username='market')
        cls.head = User.objects.get(username='head_rd')
        cls.finance = User.objects.get(username='finance')
        cls.admin = User.objects.get(username='admin')
        cls.pending = User.objects.create_user(
            username='pending', name='待确认用户', email='pending@example.test',
            password='AccountTest2026!', requested_department=cls.employee.department,
        )
        cls.travel = Application.objects.create(
            kind='travel', title='研发已提交申请', number='AUTH-SUBMITTED',
            applicant=cls.employee, department=cls.employee.department,
            status='IN_REVIEW', submitted_at=timezone.now(),
        )
        cls.draft = Application.objects.create(
            kind='travel', title='研发私有草稿', number='AUTH-DRAFT',
            applicant=cls.employee, department=cls.employee.department,
        )
        cls.market_app = Application.objects.create(
            kind='travel', title='市场已提交申请', number='AUTH-MARKET',
            applicant=cls.market, department=cls.market.department,
            status='IN_REVIEW', submitted_at=timezone.now(),
        )
        cls.node = ApprovalNode.objects.create(
            application=cls.travel, order=1, name='部门审核',
            assignee=cls.head, status='PENDING',
        )
        # 权限被拒绝时不应打开文件，故无须写入物理附件。
        cls.file = Attachment.objects.create(
            application=cls.travel, uploader=cls.employee,
            file='permission-test.pdf', original_name='测试.pdf',
            mime='application/pdf', size=10, sha256='a'*64,
        )
        cls.draft_file = Attachment.objects.create(
            application=cls.draft, uploader=cls.employee,
            file='draft-test.pdf', original_name='草稿.pdf',
            mime='application/pdf', size=10, sha256='b'*64,
        )

    def setUp(self):
        cache.clear()

    def login_as(self, user):
        self.client.force_login(user)

    def user_update(self, user, **overrides):
        data = {
            'op': 'user', 'user': user.id,
            'department': user.department_id or '',
            'roles': list(user.roles.values_list('pk', flat=True)),
        }
        for field, enabled in [('active',user.is_active),('confirmed',user.confirmed),('manager',user.manager)]:
            if enabled:
                data[field] = 'on'
        data.update(overrides)
        return self.client.post('/manage/', data)

    def test_register_normalizes_and_cannot_choose_privilege(self):
        response = self.client.post('/accounts/register/', {
            'username': ' NewUser ', 'name': ' 新员工 ', 'email': 'New@EXAMPLE.test',
            'requested_department': self.employee.department_id,
            'password1': 'Password2026!', 'password2': 'Password2026!',
            'manager': 'on', 'is_staff': 'on', 'is_superuser': 'on',
            'confirmed': 'on', 'department': self.market.department_id,
            'roles': [Role.objects.get(code='admin').id],
        })
        self.assertEqual(response.status_code,302)
        user = User.objects.get(username='newuser')
        self.assertEqual(user.email,'new@example.test')
        self.assertEqual(user.name,'新员工')
        self.assertFalse(user.manager or user.is_staff or user.is_superuser or user.confirmed)
        self.assertIsNone(user.department_id)
        self.assertFalse(user.roles.exists())
        self.assertTrue(user.check_password('Password2026!'))
        self.assertNotEqual(user.password,'Password2026!')

    def test_registered_case_variant_is_duplicate(self):
        response = self.client.post('/accounts/register/', {
            'username':'EMPLOYEE','name':'重复用户','email':'other@example.test',
            'requested_department':self.employee.department_id,
            'password1':'Password2026!','password2':'Password2026!',
        })
        self.assertContains(response,'用户名已存在')
        self.assertEqual(User.objects.filter(username__iexact='employee').count(),1)

    def test_logged_in_register_does_not_switch_account(self):
        self.login_as(self.employee)
        self.assertRedirects(self.client.get('/accounts/register/'),'/')
        self.assertEqual(int(self.client.session['_auth_user_id']),self.employee.id)

    def test_login_normalizes_username_case(self):
        response = self.client.post('/accounts/login/', {'username':' EMPLOYEE ','password':'AccountTest2026!'})
        self.assertRedirects(response,'/')
        self.assertEqual(int(self.client.session['_auth_user_id']),self.employee.id)

    def test_login_cannot_redirect_to_external_site(self):
        response = self.client.post('/accounts/login/', {
            'username':'employee','password':'AccountTest2026!','next':'https://evil.example/'})
        self.assertRedirects(response,'/')

    def test_bad_password_does_not_create_session(self):
        response = self.client.post('/accounts/login/', {'username':'employee','password':'wrong'})
        self.assertContains(response,'用户名或密码错误')
        self.assertNotIn('_auth_user_id',self.client.session)

    def test_inactive_user_cannot_login(self):
        self.employee.is_active=False;self.employee.save(update_fields=['is_active'])
        response = self.client.post('/accounts/login/', {'username':'employee','password':'AccountTest2026!'})
        self.assertEqual(response.status_code,200)
        self.assertNotIn('_auth_user_id',self.client.session)

    def test_login_rate_limit_after_five_failures(self):
        for _ in range(5):
            self.client.post('/accounts/login/', {'username':'employee','password':'wrong'})
        response = self.client.post('/accounts/login/', {'username':'employee','password':'AccountTest2026!'})
        self.assertContains(response,'登录失败次数过多')
        self.assertNotIn('_auth_user_id',self.client.session)
        cache.clear()
        self.assertRedirects(self.client.post('/accounts/login/',{
            'username':'employee','password':'AccountTest2026!'}),'/')

    def test_logout_requires_post_and_ends_session(self):
        self.login_as(self.employee)
        self.assertEqual(self.client.get('/accounts/logout/').status_code,405)
        self.assertEqual(self.client.post('/accounts/logout/').status_code,302)
        self.assertNotIn('_auth_user_id',self.client.session)
        self.assertEqual(self.client.get('/').status_code,302)

    def test_disabled_account_session_loses_access(self):
        self.login_as(self.employee)
        User.objects.filter(pk=self.employee.pk).update(is_active=False)
        self.assertEqual(self.client.get('/').status_code,302)
        self.assertEqual(self.client.post('/applications/new/travel/').status_code,302)

    def test_password_change_checks_old_password_and_keeps_own_session(self):
        self.login_as(self.employee)
        other=Client();other.force_login(self.employee)
        bad=self.client.post('/accounts/password/', {'old_password':'wrong','new_password1':'Updated2026!','new_password2':'Updated2026!'})
        self.assertEqual(bad.status_code,200)
        self.employee.refresh_from_db();self.assertTrue(self.employee.check_password('AccountTest2026!'))
        response=self.client.post('/accounts/password/',{'old_password':'AccountTest2026!','new_password1':'Updated2026!','new_password2':'Updated2026!'})
        self.assertRedirects(response,'/accounts/profile/')
        self.employee.refresh_from_db();self.assertTrue(self.employee.check_password('Updated2026!'))
        self.assertEqual(self.client.get('/').status_code,200)
        self.assertEqual(other.get('/').status_code,302)

    def test_profile_only_updates_name_and_email(self):
        self.login_as(self.employee)
        response=self.client.post('/accounts/profile/', {
            'name':'更新姓名','email':'Updated@Example.Test','manager':'on',
            'is_superuser':'on','department':self.market.department_id,'roles':Role.objects.get(code='admin').id})
        self.assertRedirects(response,'/accounts/profile/')
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.name,'更新姓名');self.assertEqual(self.employee.email,'updated@example.test')
        self.assertFalse(self.employee.manager or self.employee.is_superuser)
        self.assertNotEqual(self.employee.department_id,self.market.department_id)
        self.assertFalse(self.employee.roles.filter(code='admin').exists())

    def test_profile_duplicate_email_has_error(self):
        self.login_as(self.employee)
        response=self.client.post('/accounts/profile/',{'name':'员工','email':self.market.email.upper()})
        self.assertContains(response,'邮箱已存在')
        self.employee.refresh_from_db();self.assertNotEqual(self.employee.email,self.market.email)

    def test_profile_unique_race_is_form_error_not_server_error(self):
        self.login_as(self.employee)
        with patch.object(ProfileForm,'save',side_effect=IntegrityError('duplicate')):
            response=self.client.post('/accounts/profile/',{'name':'员工','email':'free@example.test'})
        self.assertContains(response,'邮箱已存在')

    def test_pending_user_cannot_start_application(self):
        self.login_as(self.pending)
        self.assertRedirects(self.client.post('/applications/new/travel/'),'/')
        self.assertFalse(Application.objects.filter(applicant=self.pending).exists())

    def test_admin_confirms_department_assigns_roles_and_audits(self):
        self.login_as(self.admin)
        roles=list(Role.objects.filter(code__in=['employee','finance']).values_list('id',flat=True))
        response=self.user_update(self.pending,department=self.market.department_id,confirmed='on',roles=roles)
        self.assertEqual(response.status_code,302)
        self.pending.refresh_from_db();self.assertTrue(self.pending.confirmed)
        self.assertEqual(self.pending.department_id,self.market.department_id)
        self.assertEqual(self.pending.roles.count(),2)
        audit=Audit.objects.get(action='user',target=f'user:{self.pending.id}')
        self.assertFalse(audit.detail['before']['confirmed']);self.assertTrue(audit.detail['after']['confirmed'])
        self.login_as(self.pending)
        self.assertEqual(self.client.post('/applications/new/travel/').status_code,302)
        self.assertTrue(Application.objects.filter(applicant=self.pending).exists())

    def test_unconfirmed_or_nonmanager_cannot_manage(self):
        self.login_as(self.employee)
        self.assertEqual(self.client.post('/manage/',{'op':'grant','user':self.employee.id,'enterprise':'on'}).status_code,403)
        self.pending.manager=True;self.pending.save(update_fields=['manager'])
        self.login_as(self.pending)
        self.assertEqual(self.client.get('/manage/').status_code,403)
        self.assertNotContains(self.client.get('/'),'href="/manage/"',html=False)
        self.assertFalse(Audit.objects.exists())

    def test_admin_role_label_alone_does_not_grant_management(self):
        self.employee.roles.add(Role.objects.get(code='admin'))
        self.login_as(self.employee)
        self.assertEqual(self.client.get('/manage/').status_code,403)

    def test_unknown_role_rejects_entire_user_update(self):
        self.login_as(self.admin)
        response=self.user_update(self.employee,department=self.market.department_id,roles=[999999])
        self.assertEqual(response.status_code,400)
        self.employee.refresh_from_db();self.assertNotEqual(self.employee.department_id,self.market.department_id)
        self.assertFalse(Audit.objects.exists())

    def test_confirmed_user_requires_active_department(self):
        self.login_as(self.admin)
        self.assertEqual(self.user_update(self.pending,confirmed='on',department='').status_code,400)
        self.employee.department.active=False;self.employee.department.save(update_fields=['active'])
        self.assertEqual(self.user_update(self.pending,confirmed='on',department=self.employee.department_id).status_code,400)
        self.pending.refresh_from_db();self.assertFalse(self.pending.confirmed)

    def test_admin_cannot_lock_self_out(self):
        self.login_as(self.admin)
        for field in ['active','manager','confirmed']:
            self.assertEqual(self.user_update(self.admin,**{field:''}).status_code,400)
        self.admin.refresh_from_db();self.assertTrue(self.admin.manager and self.admin.is_active and self.admin.confirmed)

    def test_department_creation_and_state_changes_are_audited(self):
        self.login_as(self.admin)
        self.assertEqual(self.client.post('/manage/',{'op':'department','name':'行政部'}).status_code,302)
        department=Department.objects.get(name='行政部')
        self.assertEqual(self.client.post('/manage/',{'op':'department','name':'行政部'}).status_code,400)
        self.assertEqual(self.client.post('/manage/',{'op':'department_state','department':department.id}).status_code,302)
        department.refresh_from_db();self.assertFalse(department.active)
        self.assertEqual(Audit.objects.filter(target=f'department:{department.id}').count(),2)
        self.assertEqual(self.client.post('/manage/',{'op':'department_state','department':department.id,'active':'on'}).status_code,302)
        department.refresh_from_db();self.assertTrue(department.active)

    def test_disabled_department_not_available_to_registration(self):
        self.employee.department.active=False;self.employee.department.save(update_fields=['active'])
        response=self.client.post('/accounts/register/',{
            'username':'disableddept','name':'员工','email':'disabled@example.test',
            'requested_department':self.employee.department_id,'password1':'Password2026!','password2':'Password2026!'})
        self.assertEqual(response.status_code,200)
        self.assertFalse(User.objects.filter(username='disableddept').exists())

    def test_disabled_department_blocks_new_copy_and_submit(self):
        self.employee.department.active=False;self.employee.department.save(update_fields=['active'])
        self.login_as(self.employee)
        self.assertRedirects(self.client.post('/applications/new/travel/'),'/')
        with self.assertRaises(BusinessError):
            transition(self.draft.id,self.employee,'submit',0,'test')
        self.travel.status='WITHDRAWN';self.travel.save(update_fields=['status'])
        self.assertEqual(self.client.post(f'/applications/{self.travel.id}/copy/').status_code,403)

    def test_cross_department_list_detail_edit_and_files_denied(self):
        self.login_as(self.market)
        response=self.client.get('/applications/?scope=authorized')
        self.assertNotContains(response,self.travel.title);self.assertNotContains(response,self.draft.title)
        for url in [f'/applications/{self.travel.id}/',f'/applications/{self.draft.id}/edit/',f'/attachments/{self.file.id}/preview/',f'/attachments/{self.file.id}/download/']:
            self.assertEqual(self.client.get(url).status_code,404,url)
        for url in [f'/applications/{self.draft.id}/edit/',f'/applications/{self.draft.id}/delete/',f'/applications/{self.draft.id}/upload/']:
            self.assertEqual(self.client.post(url,{}).status_code,404,url)

    def test_manager_has_no_implicit_business_access(self):
        self.login_as(self.admin)
        self.assertEqual(self.client.get(f'/applications/{self.travel.id}/').status_code,404)
        self.assertEqual(self.client.get(f'/attachments/{self.file.id}/download/').status_code,404)

    def test_department_grant_does_not_expose_other_drafts_or_departments(self):
        self.login_as(self.head)
        self.assertEqual(self.client.get(f'/applications/{self.travel.id}/').status_code,200)
        self.assertEqual(self.client.get(f'/applications/{self.draft.id}/').status_code,404)
        self.assertEqual(self.client.get(f'/applications/{self.market_app.id}/').status_code,404)

    def test_enterprise_grant_excludes_other_users_drafts_and_files(self):
        DataGrant.objects.create(user=self.admin,enterprise=True)
        self.login_as(self.admin)
        self.assertEqual(self.client.get(f'/applications/{self.travel.id}/').status_code,200)
        self.assertEqual(self.client.get(f'/applications/{self.market_app.id}/').status_code,200)
        self.assertEqual(self.client.get(f'/applications/{self.draft.id}/').status_code,404)
        self.assertEqual(self.client.get(f'/attachments/{self.draft_file.id}/download/').status_code,404)
        self.assertNotContains(self.client.get('/applications/?scope=authorized'),self.draft.title)

    def test_grant_and_revoke_take_effect_immediately(self):
        self.login_as(self.admin)
        grant_data={'op':'grant','user':self.market.id,'department':self.employee.department_id}
        self.assertEqual(self.client.post('/manage/',grant_data).status_code,302)
        self.assertEqual(self.client.post('/manage/',grant_data).status_code,302)
        grant=DataGrant.objects.get(user=self.market,department=self.employee.department)
        self.login_as(self.market)
        self.assertEqual(self.client.get(f'/applications/{self.travel.id}/').status_code,200)
        self.login_as(self.admin)
        self.assertEqual(self.client.post('/manage/',{'op':'revoke','grant':grant.id}).status_code,302)
        self.login_as(self.market)
        self.assertEqual(self.client.get(f'/applications/{self.travel.id}/').status_code,404)
        self.assertEqual(Audit.objects.filter(action='revoke').count(),1)

    def test_bad_management_ids_are_errors_not_partial_updates(self):
        self.login_as(self.admin)
        for data in [
            {'op':'user','user':'not-an-id','confirmed':'on'},
            {'op':'grant','user':self.market.id,'department':'not-an-id'},
            {'op':'grant','user':self.pending.id,'enterprise':'on'},
            {'op':'assignment','purpose':'head','primary':self.employee.id},
            {'op':'assignment','purpose':'finance','primary':self.employee.id,'alternate':self.employee.id},
            {'op':'revoke','grant':'not-an-id'},
        ]:
            self.assertEqual(self.client.post('/manage/',data).status_code,400,data)
        self.assertFalse(Audit.objects.exists())

    def test_role_and_query_grant_do_not_permit_approval(self):
        self.market.roles.add(Role.objects.get(code='finance'))
        DataGrant.objects.create(user=self.market,enterprise=True)
        self.login_as(self.market)
        response=self.client.post(f'/applications/{self.travel.id}/action/approve/',{
            'version':0,'action_key':'foreign-approve','node':self.node.id})
        self.assertEqual(response.status_code,403)
        self.travel.refresh_from_db();self.assertEqual(self.travel.status,'IN_REVIEW')
        self.assertFalse(ApprovalRecord.objects.filter(application=self.travel).exists())

    def test_csrf_required_on_login_and_management(self):
        client=Client(enforce_csrf_checks=True)
        self.assertEqual(client.post('/accounts/login/',{'username':'employee','password':'AccountTest2026!'}).status_code,403)
        client.force_login(self.admin)
        self.assertEqual(client.post('/manage/',{'op':'department','name':'未授权提交'}).status_code,403)
        client.get('/manage/')
        token=client.cookies['csrftoken'].value
        self.assertEqual(client.post('/manage/',{'op':'department','name':'行政部','csrfmiddlewaretoken':token}).status_code,302)

    def test_anonymous_business_pages_require_login(self):
        for url in ['/','/accounts/profile/','/manage/','/applications/','/tasks/',f'/applications/{self.travel.id}/',f'/attachments/{self.file.id}/download/']:
            self.assertEqual(self.client.get(url).status_code,302,url)

    def test_reinitializing_does_not_restore_revoked_query_grant(self):
        DataGrant.objects.filter(user=self.head,department=self.employee.department).delete()
        with patch.dict(os.environ, {'DEMO_PASSWORD':'ChangedTestPassword!'}):
            call_command('seed_demo', stdout=io.StringIO())
        self.assertFalse(DataGrant.objects.filter(user=self.head,department=self.employee.department).exists())
        self.head.refresh_from_db()
        self.assertTrue(self.head.check_password('AccountTest2026!'))
