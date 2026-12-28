"""申请列表、待办和统计共用的筛选条件。"""
from datetime import datetime, time, timedelta

from django import forms
from django.core.paginator import Paginator
from django.db.models import Q
from django.utils import timezone

from .models import Application, DataGrant, Department
from .services import visible_applications


class SearchForm(forms.Form):
    scope = forms.ChoiceField(label='查询范围', required=False)
    kind = forms.ChoiceField(label='业务类型', required=False, choices=[('', '全部')] + Application.TYPES)
    status = forms.ChoiceField(label='申请状态', required=False, choices=[('', '全部')] + Application.STATES)
    start = forms.DateField(label='提交起日', required=False, input_formats=['%Y-%m-%d'],
                            widget=forms.DateInput(attrs={'type': 'date'}))
    end = forms.DateField(label='提交止日', required=False, input_formats=['%Y-%m-%d'],
                          widget=forms.DateInput(attrs={'type': 'date'}))
    q = forms.CharField(label='关键词', required=False, max_length=160,
                        widget=forms.TextInput(attrs={'placeholder': '标题或编号'}))
    sort = forms.ChoiceField(label='排序', required=False, choices=[
        ('', '最近更新'), ('newest', '最近提交'), ('oldest', '最早提交'),
        ('high', '金额从高到低'), ('low', '金额从低到高')])
    page_size = forms.IntegerField(label='每页条数', required=False, min_value=1, max_value=100,
                                   widget=forms.NumberInput(attrs={'placeholder': '20'}))
    page = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput)

    def __init__(self, params, user, mode):
        super().__init__(params)
        self.user = user
        self.mode = mode
        if mode == 'tasks':
            del self.fields['scope']
            del self.fields['sort']
        else:
            scopes = [('', '我的申请')]
            if mode == 'list':
                scopes.append(('authorized', '全部可见申请'))
            grants = DataGrant.objects.filter(user=user)
            departments = Department.objects.order_by('name')
            if grants.filter(enterprise=True).exists():
                scopes.append(('enterprise', '全企业'))
            else:
                departments = departments.filter(pk__in=grants.values('department_id'))
            scopes.extend((f'dept-{d.pk}', d.name) for d in departments)
            self.fields['scope'].choices = scopes
        if mode == 'stats':
            for key in ('sort', 'page_size', 'page'):
                del self.fields[key]
        if mode != 'list' or params.get('submitted') == '1':
            self.fields['status'].choices = [('', '全部')] + Application.STATES[1:]

    def clean(self):
        data = super().clean()
        start, end = data.get('start'), data.get('end')
        if start and end and start > end:
            raise forms.ValidationError('提交起日不能晚于提交止日。')
        if any(d and not 1001 <= d.year <= 9998 for d in (start, end)):
            raise forms.ValidationError('请填写有效的提交日期范围。')
        return data

    def results(self):
        if not self.is_valid():
            return Application.objects.none()
        data = self.cleaned_data
        scope = data.get('scope')
        # 先按当前账号的授权确定可见范围。部门取申请上保存的提交部门。
        if self.mode == 'tasks' or scope == 'authorized':
            qs = visible_applications(self.user)
        elif scope == 'enterprise':
            qs = Application.objects.exclude(status='DRAFT')
        elif scope and scope.startswith('dept-'):
            qs = Application.objects.filter(department_id=int(scope[5:])).exclude(status='DRAFT')
        else:
            qs = Application.objects.filter(applicant=self.user)
        if self.mode != 'list' or self.data.get('submitted') == '1':
            qs = qs.exclude(status='DRAFT')
        for key in ('kind', 'status'):
            if data[key]:
                qs = qs.filter(**{key: data[key]})
        if data['q']:
            qs = qs.filter(Q(title__icontains=data['q']) | Q(number__icontains=data['q']))
        if data['start']:
            start = datetime.combine(data['start'], time.min)
            qs = qs.filter(submitted_at__gte=timezone.make_aware(start))
        if data['end']:
            end = datetime.combine(data['end'] + timedelta(days=1), time.min)
            qs = qs.filter(submitted_at__lt=timezone.make_aware(end))
        order = {'newest': '-submitted_at', 'oldest': 'submitted_at',
                 'high': '-amount', 'low': 'amount'}.get(data.get('sort'), '-updated_at')
        return qs.order_by(order, '-pk')

    def paginate(self, qs):
        size = self.cleaned_data.get('page_size') or 20
        return Paginator(qs, size).get_page(self.cleaned_data.get('page') or 1)
