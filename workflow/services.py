import re

from approval.models import ApproverAssignment, User
from approval.permissions import can_apply
from approval.services import BusinessError, day, optional_text
from .design import number
from .models import WorkflowTemplate


def current_version(template_id, user):
    template = WorkflowTemplate.objects.select_for_update().get(pk=template_id)
    if not can_apply(user) or not template.departments.filter(pk=user.department_id).exists():
        raise BusinessError('当前部门不能使用此模板。', 403)
    version = template.latest()
    if not template.enabled or not version:
        raise BusinessError('模板未发布或已停用，不能新建或提交申请。', 409)
    return version


def compatible_answers(submission, version, copy=False):
    old_types = {f['key']: f['type'] for f in submission.version.config['fields']}
    answers = {}
    for field in version.config['fields']:
        key, kind = field['key'], field['type']
        if old_types.get(key) != kind or key not in submission.answers:
            continue
        value = submission.answers[key]
        if kind == 'file' and copy:
            continue
        if kind == 'radio' and value not in field['options']:
            continue
        answers[key] = value
    return answers


def check_answers(app, fields, answers, submitting):
    files = set(app.attachments.filter(uploader=app.applicant).values_list('pk', flat=True))
    labels = {f['key']: f['label'] for f in fields}
    dates = {}
    for field in fields:
        key, label, kind = field['key'], field['label'], field['type']
        value = answers.get(key)
        if value is None or value == '':
            if submitting and field['required']:
                raise BusinessError(f'“{label}”必填。')
            continue
        if kind == 'file':
            if type(value) is not int or value not in files:
                raise BusinessError(f'“{label}”的附件无效，请重新上传。')
            files.remove(value)
        elif kind in ('text', 'textarea'):
            value = optional_text(value, label, int(field['limit']))
            if kind == 'text' and ('\n' in value or '\r' in value):
                raise BusinessError(f'“{label}”只能填写一行。')
            if submitting and field['required'] and not value:
                raise BusinessError(f'“{label}”必填。')
        elif kind == 'radio':
            if value not in field['options']:
                raise BusinessError(f'“{label}”的选项无效，请重新选择。')
        elif kind == 'number':
            n = number(value, label)
            if field['min'] and n < number(field['min'], label):
                raise BusinessError(f'{label}不能小于 {field["min"]}。')
            if field['max'] and n > number(field['max'], label):
                raise BusinessError(f'{label}不能大于 {field["max"]}。')
        elif kind == 'date':
            if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                raise BusinessError(f'{label}请使用年-月-日格式。')
            dates[key] = day(value, label)
    for field in fields:
        key, ref = field['key'], field['after']
        if key in dates and ref in dates and dates[key] < dates[ref]:
            raise BusinessError(f'{labels[key]}不能早于{labels[ref]}。')
    if files:
        raise BusinessError('存在未关联字段的附件，请重新编辑草稿。')


def resolve_nodes(app, nodes):
    route = []
    for order, node in enumerate(nodes, 1):
        if node['rule'] == 'head':
            rows = ApproverAssignment.objects.select_related('primary', 'alternate')
            try:
                head = rows.get(purpose='head', department_id=app.department_id)
            except (ApproverAssignment.DoesNotExist, ApproverAssignment.MultipleObjectsReturned):
                raise BusinessError('部门负责人配置缺失或重复，请联系管理员。')
            candidates = [head.primary, head.alternate]
        else:
            candidates = [User.objects.filter(pk=node['user']).first()]
        for person in candidates:
            if person and person.is_active and person.confirmed and person.pk != app.applicant_id:
                break
        else:
            raise BusinessError(f'“{node["name"]}”审批人不可用或会产生自审，请联系管理员。')
        route.append({'order': order, 'name': node['name'], 'purpose': node['rule'],
                      'user_id': person.pk, 'name_snapshot': str(person)})
    return route


def submission_snapshot(app, user):
    submission = app.custom
    version = current_version(submission.version.template_id, user)
    if submission.version_id != version.pk:
        raise BusinessError('模板已更新，请编辑草稿并按最新版本重新保存。', 409)
    config = version.config
    check_answers(app, config['fields'], submission.answers, submitting=True)
    return {
        'template_id': version.template_id, 'template_version': version.number,
        'config': config, 'payload': submission.answers,
        'route': resolve_nodes(app, config['nodes']),
    }


def field_rows(app, fields, answers):
    files = {f.pk: f for f in app.attachments.all()}
    rows = []
    for field in fields:
        value = answers.get(field['key'], '')
        row = {**field, 'value': value}
        if field['type'] == 'file':
            row['attachment'] = files.get(value)
        rows.append(row)
    return rows


def preview(app):
    if app.status == 'DRAFT':
        version = app.custom.version
        config, answers, number = version.config, app.custom.answers, version.number
    else:
        config = app.snapshot['config']
        answers = app.snapshot['payload']
        number = app.snapshot['template_version']
    return {'custom_rows': field_rows(app, config['fields'], answers),
            'template_name': config['name'], 'template_version': number}
