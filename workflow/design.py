import json
import re

from django import forms
from django.core.exceptions import ValidationError

from approval.models import ApproverAssignment, Department, User
from approval.services import BusinessError, optional_text

FIELD_TYPES = {
    'text': '单行文本', 'textarea': '多行文本', 'number': '数字或金额',
    'date': '日期', 'radio': '单选', 'file': '附件',
}


def users():
    return User.objects.filter(is_active=True, confirmed=True).order_by('username')


def read_design(post):
    try:
        fields = json.loads(post.get('fields', '[]'))
        nodes = json.loads(post.get('nodes', '[]'))
    except (ValueError, RecursionError):
        raise BusinessError('表单配置格式不正确。')
    if not isinstance(fields, list) or not isinstance(nodes, list):
        raise BusinessError('字段与节点必须为列表。')
    if len(fields) > 80 or len(nodes) > 30:
        raise BusinessError('最多设置 80 个字段、30 个节点。')

    config = {
        'name': optional_text(post.get('name'), '模板名称', 100),
        'description': optional_text(post.get('description'), '模板说明', 2000),
        'departments': post.getlist('departments'),
        'fields': [], 'nodes': [],
    }
    for row in fields:
        if not isinstance(row, dict) or type(row.get('required', False)) is not bool:
            raise BusinessError('字段格式或必填设置不正确。')
        field = {}
        for key in ['key', 'label', 'type', 'limit', 'min', 'max', 'after']:
            field[key] = optional_text(row.get(key), '字段设置', 80)
        field['required'] = row.get('required', False)
        options = optional_text(row.get('options'), '单选选项', 2000)
        field['options'] = [s.strip() for s in options.splitlines()]
        config['fields'].append(field)

    for row in nodes:
        if not isinstance(row, dict) or set(row) - {'name', 'rule', 'user'}:
            raise BusinessError('仅允许按列表顺序审批，不能跳转或形成循环。')
        config['nodes'].append({
            'name': optional_text(row.get('name'), '节点名称', 80),
            'rule': optional_text(row.get('rule'), '审批规则', 20),
            'user': optional_text(row.get('user'), '审批用户', 20),
        })
    return config


def number(value, label):
    try:
        return forms.DecimalField(max_digits=16, decimal_places=2).clean(value)
    except ValidationError:
        raise BusinessError(f'{label}须为有效数字，整数最多 14 位，小数最多 2 位。')


def check_fields(fields):
    if not fields:
        raise BusinessError('请至少添加一个表单字段。')
    keys = {}
    for i, field in enumerate(fields, 1):
        key, label, kind = field['key'], field['label'], field['type']
        if not label:
            raise BusinessError(f'请填写第 {i} 个字段的名称。')
        if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_]{0,39}', key):
            raise BusinessError(f'{label}的标识须以字母开头，只能包含英文、数字和下划线，最多 40 位。')
        if key in keys:
            raise BusinessError(f'字段标识 {key} 重复。')
        if kind not in FIELD_TYPES:
            raise BusinessError(f'{label}的字段类型无效。')
        keys[key] = kind
        if kind == 'radio':
            options = field['options']
            if len(options) < 2 or '' in options or len(set(options)) != len(options):
                raise BusinessError(f'{label}至少需要两个不同的选项，不能留空或重复。')
        if kind in ('text', 'textarea'):
            limit = field['limit'] or ('300' if kind == 'text' else '3000')
            if not limit.isascii() or not limit.isdigit() or not 1 <= int(limit) <= 5000:
                raise BusinessError(f'{label}的字数上限应为 1 至 5000 的整数。')
            field['limit'] = str(int(limit))
        if kind == 'number':
            low = number(field['min'], label + '最小值') if field['min'] else None
            high = number(field['max'], label + '最大值') if field['max'] else None
            if low is not None and high is not None and low > high:
                raise BusinessError(f'{label}的最小值不能大于最大值。')

    for field in fields:
        ref = field['after']
        if ref and (field['type'] != 'date' or keys.get(ref) != 'date' or ref == field['key']):
            raise BusinessError(f'“{field["label"]}”应引用另一个已存在的日期字段标识。')


def check_design(config):
    if not config['name']:
        raise BusinessError('请填写模板名称。')
    departments = {str(d.pk): d for d in Department.objects.filter(active=True)}
    ids = config['departments']
    if not ids or any(pk not in departments for pk in ids):
        raise BusinessError('请至少选择一个有效部门，并移除已停用的部门。')
    config['department_names'] = [str(departments[pk]) for pk in ids]
    check_fields(config['fields'])
    if len(config['nodes']) < 2:
        raise BusinessError('至少需要两个审批节点。')
    people = {str(p.pk): p for p in users()}
    for i, node in enumerate(config['nodes'], 1):
        if not node['name'] or node['rule'] not in ('head', 'user'):
            raise BusinessError(f'第 {i} 个节点的名称或审批规则不完整。')
        if node['rule'] == 'user':
            if node['user'] not in people:
                raise BusinessError(f'第 {i} 个节点请选择已确认且启用的审批用户。')
            node['person'] = str(people[node['user']])
        else:
            node['user'] = ''
            for pk in ids:
                head = ApproverAssignment.objects.filter(purpose='head', department_id=pk)
                if head.count() != 1:
                    raise BusinessError(f'请先在系统管理中为{departments[pk]}配置唯一的部门负责人。')
                assignment = head.first()
                if str(assignment.primary_id) not in people and str(assignment.alternate_id) not in people:
                    raise BusinessError(f'{departments[pk]}负责人和替代人均不可用。')
