import json
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from approval.models import Application, ApproverAssignment, Audit, Notification
from approval.tests import Fixtures
from .models import WorkflowTemplate


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class WorkflowTests(Fixtures, TestCase):
    def setUp(self):
        self.setup_demo()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        media = override_settings(MEDIA_ROOT=folder.name)
        media.enable()
        self.addCleanup(media.disable)
        self.fields = [
            dict(key='reason', label='请假原因', type='textarea', required=True, limit='100'),
            dict(key='handover', label='工作交接', type='text'),
            dict(key='days', label='请假天数', type='number', min='0.5', max='30', required=True),
            dict(key='start', label='开始日期', type='date', required=True),
            dict(key='end', label='结束日期', type='date', after='start', required=True),
            dict(key='type', label='请假类型', type='radio', options='事假\n病假\n年假', required=True),
            dict(key='proof', label='病假证明', type='file', required=True),
        ]
        self.nodes = [dict(name='部门审核', rule='head'),
                      dict(name='负责人批准', rule='user', user=str(self.leader.pk))]
        self.values = dict(field_reason='身体不适', field_handover='小王', field_days='1',
                           field_start='2026-12-25', field_end='2026-12-25', field_type='病假')

    def design(self, operation='publish', template=None, **changes):
        self.client.force_login(self.admin)
        data = dict(name='请假申请', description='请上传证明', departments=[self.employee.department_id],
                    fields=json.dumps(self.fields), nodes=json.dumps(self.nodes),
                    revision=template.revision if template else 0, operation=operation)
        data.update(changes)
        url = reverse('workflow_edit', args=[template.pk]) if template else reverse('workflow_new')
        return self.client.post(url, data)

    def toggle(self, template):
        self.client.force_login(self.admin)
        result = self.client.post(reverse('workflow_toggle', args=[template.pk]), {'revision': template.revision})
        self.assertEqual(result.status_code, 302)
        template.refresh_from_db()

    def publish(self):
        self.assertEqual(self.design().status_code, 302)
        template = WorkflowTemplate.objects.get()
        self.toggle(template)
        return template

    def draft(self, template, user=None):
        self.client.force_login(user or self.employee)
        response = self.client.post(reverse('workflow_create', args=[template.pk]))
        self.assertEqual(response.status_code, 302)
        app = Application.objects.latest('pk')
        self.assertContains(self.client.get(response.url), self.fields[-1]['label'])
        return app

    def save(self, app, upload=True, **values):
        data = {**self.values, 'version': app.version,
                'template_version': app.custom.version.template.latest().pk, **values}
        if upload:
            data['field_proof'] = SimpleUploadedFile('证明.pdf', b'%PDF-1.4\nproof\n%%EOF', 'application/pdf')
        response = self.client.post(reverse('edit', args=[app.pk]), data)
        app.refresh_from_db()
        return response

    def action(self, app, user, action, **values):
        self.client.force_login(user)
        node = app.nodes.filter(status='PENDING').first()
        data = {'version': app.version, 'action_key': f'{action}-{app.version}',
                'node': node.pk if node else '', **values}
        response = self.client.post(reverse('action', args=[app.pk, action]), data)
        app.refresh_from_db()
        return response

    def test_two_steps_history_and_query(self):
        template = self.publish()
        app = self.draft(template)
        self.assertEqual(self.save(app).status_code, 302)
        self.assertEqual(self.action(app, self.employee, 'submit').status_code, 302)
        self.assertEqual(app.status, 'IN_REVIEW')
        self.assertEqual(list(app.nodes.values_list('assignee_id', flat=True)), [self.head.pk, self.leader.pk])
        self.assertTrue(Notification.objects.filter(recipient=self.head).exists())
        self.assertEqual(self.action(app, self.leader, 'approve').status_code, 403)
        self.assertEqual(self.action(app, self.employee, 'approve').status_code, 403)
        self.client.force_login(self.head)
        self.assertContains(self.client.get('/tasks/?kind=custom'), '请假申请')
        self.assertEqual(self.action(app, self.head, 'approve').status_code, 302)
        self.assertEqual(self.action(app, self.head, 'approve', version=1, action_key='repeat').status_code, 409)
        self.assertTrue(Notification.objects.filter(recipient=self.leader).exists())
        self.assertEqual(self.action(app, self.leader, 'approve').status_code, 302)
        self.assertEqual(app.status, 'APPROVED')
        self.assertEqual(app.records.count(), 3)
        self.assertTrue(Notification.objects.filter(recipient=self.employee, application=app).exists())
        self.assertEqual(Audit.objects.filter(target=app.number).count(), 3)
        self.client.force_login(self.employee)
        detail = self.client.get(reverse('detail', args=[app.pk]))
        for text in ['身体不适', '证明.pdf', '部门审核', '负责人批准', '已通过', 'V1']:
            self.assertContains(detail, text)
        self.assertContains(self.client.get('/applications/?kind=custom'), app.number)
        self.assertEqual(self.client.get('/statistics/?kind=custom').context['total'], 1)
        download = self.client.get(reverse('download', args=[app.attachments.get().pk]))
        self.assertEqual(download.status_code, 200)
        self.assertIn(b'proof', b''.join(download.streaming_content))

    def test_draft_and_versions_are_separate(self):
        t = self.publish()
        old = self.draft(t)
        self.save(old)
        self.action(old, self.employee, 'submit')
        draft = self.draft(t)
        self.save(draft)
        self.fields.append(dict(key='contact', label='紧急联系人', type='text', required=True))
        self.nodes.reverse()
        self.assertEqual(self.design('draft', t, name='改名中', departments=[self.market.department_id]).status_code, 302)
        t.refresh_from_db()
        self.assertEqual(t.name, '请假申请')
        self.assertTrue(t.departments.filter(pk=self.employee.department_id).exists())
        self.assertEqual(t.versions.count(), 1)
        self.assertContains(self.client.get(reverse('workflow_edit', args=[t.pk])), '改名中')
        self.assertEqual(self.design(template=t, name='新版请假').status_code, 302)
        t.refresh_from_db()
        self.assertEqual(t.versions.count(), 2)
        self.assertContains(self.client.get(reverse('workflow_versions', args=[t.pk])), 'V2')
        with self.assertRaises(ValueError):
            t.latest().save()
        self.assertEqual(self.action(draft, self.employee, 'submit').status_code, 409)
        self.assertContains(self.client.get(reverse('edit', args=[draft.pk])), '紧急联系人')
        self.assertEqual(self.save(draft, upload=False).status_code, 302)
        self.assertContains(self.action(draft, self.employee, 'submit'), '紧急联系人', status_code=400)
        self.save(draft, upload=False, field_contact='小李')
        self.action(draft, self.employee, 'submit')
        self.assertEqual(draft.nodes.first().assignee_id, self.leader.pk)
        self.assertEqual(self.draft(t).custom.version.number, 2)
        ApproverAssignment.objects.filter(purpose='head', department=self.employee.department).update(primary=self.finance)
        self.toggle(t)
        self.client.force_login(self.employee)
        self.assertEqual(self.client.post(reverse('workflow_create', args=[t.pk])).status_code, 409)
        self.assertEqual(self.action(Application.objects.latest('pk'), self.employee, 'submit').status_code, 409)
        detail = self.client.get(reverse('detail', args=[old.pk]))
        self.assertContains(detail, 'V1')
        self.assertNotContains(detail, '紧急联系人')
        self.assertEqual(self.action(old, self.head, 'approve').status_code, 302)
        self.action(old, self.leader, 'approve')
        self.assertEqual(old.status, 'APPROVED')

    def test_reject_withdraw_copy_delete(self):
        t = self.publish()
        app = self.draft(t)
        self.save(app)
        self.action(app, self.employee, 'submit')
        self.assertEqual(self.action(app, self.head, 'reject', opinion='  ').status_code, 400)
        self.action(app, self.head, 'reject', opinion='请补充材料')
        self.assertEqual(app.status, 'REJECTED')
        self.client.force_login(self.employee)
        self.assertEqual(self.client.post(reverse('copy', args=[app.pk])).status_code, 302)
        copy = app.copies.get()
        self.assertNotIn('proof', copy.custom.answers)
        self.assertEqual(copy.custom.answers['reason'], '身体不适')
        self.save(copy)
        self.action(copy, self.employee, 'submit')
        self.action(copy, self.employee, 'withdraw')
        self.assertEqual(copy.status, 'WITHDRAWN')
        self.assertFalse(copy.nodes.exclude(status='CANCELLED').exists())
        self.assertEqual(self.action(copy, self.head, 'approve').status_code, 409)
        self.client.force_login(self.employee)
        self.client.post(reverse('copy', args=[copy.pk]))
        self.client.post(reverse('delete', args=[copy.copies.get().pk]))
        self.assertFalse(copy.copies.exists())

    def test_department_permission_and_self_approval(self):
        self.nodes[1]['user'] = str(self.employee.pk)
        t = self.publish()
        self.client.force_login(self.market)
        self.assertNotContains(self.client.get(reverse('workflow_available')), t.name)
        self.assertEqual(self.client.post(reverse('workflow_create', args=[t.pk])).status_code, 403)
        app = self.draft(t)
        self.save(app)
        self.assertContains(self.action(app, self.employee, 'submit'), '自审', status_code=400)
        self.assertFalse(app.nodes.exists())
        for name in ['workflow_toggle', 'workflow_edit', 'workflow_versions']:
            self.assertEqual(self.client.post(reverse(name, args=[t.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('workflow_new')).status_code, 403)
        self.client.force_login(self.market)
        for name in ['detail', 'edit', 'delete']:
            self.assertEqual(self.client.post(reverse(name, args=[app.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('download', args=[app.attachments.get().pk])).status_code, 404)

    def test_validation_and_attachment_removal(self):
        app = self.draft(self.publish())
        for changes in [dict(field_days='NaN'), dict(field_days='0'), dict(field_days='30.1'),
                        dict(field_type='无效'), dict(field_end='2026-12-01'), dict(field_reason='a' * 101)]:
            self.assertEqual(self.save(app, upload=False, **changes).status_code, 400)
        self.save(app)
        self.assertEqual(self.save(app, upload=False, remove_proof='on').status_code, 302)
        self.assertFalse(app.attachments.exists())
        self.assertContains(self.action(app, self.employee, 'submit'), '病假证明', status_code=400)

    def test_different_form_alternate_and_repeated_click(self):
        self.fields = [dict(key='items', label='申请的设备', type='text', required=True)]
        template = self.publish()
        app = self.draft(template, self.head)
        self.assertEqual(self.save(app, upload=False, field_items='会议投影仪').status_code, 302)
        self.assertEqual(self.action(app, self.head, 'submit').status_code, 302)
        first = app.nodes.first()
        self.assertEqual(first.assignee.username, 'alternate')
        version = app.version
        for _ in range(2):
            result = self.action(app, first.assignee, 'approve', node=first.pk,
                                 version=version, action_key='same-click')
            self.assertEqual(result.status_code, 302)
        self.assertEqual(app.records.filter(action='approve').count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.leader).count(), 1)
        self.assertContains(self.client.get(reverse('detail', args=[app.pk])), '会议投影仪')

    def test_publish_checks_and_admin_audit(self):
        for fields in [[], self.fields * 2, [dict(key='x', label='测试', type='unknown')],
                       [dict(key='x', label='选择', type='radio', options='A\nA')], [self.fields[4]]]:
            self.assertEqual(self.design(fields=json.dumps(fields)).status_code, 400)
        for nodes in [[], self.nodes[:1], self.nodes + [dict(rule='head', name='')],
                      self.nodes + [dict(rule='user', name='审批', user='999999')],
                      self.nodes + [dict(name='循环', rule='head', next=1)]]:
            self.assertEqual(self.design(nodes=json.dumps(nodes)).status_code, 400)
        self.assertFalse(WorkflowTemplate.objects.exists())
        self.assertEqual(self.design('draft', fields='[]', nodes='[]').status_code, 302)
        t = WorkflowTemplate.objects.get()
        self.assertFalse(t.enabled)
        self.assertEqual(self.design(template=t).status_code, 302)
        self.assertEqual(self.design(template=t).status_code, 409)
        self.assertEqual(Audit.objects.filter(target=f'template:{t.pk}').count(), 2)
