from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from approval.models import Audit, Department
from approval.permissions import manager_required
from approval.services import BusinessError
from .design import FIELD_TYPES, check_design, read_design, users
from .models import WorkflowTemplate


@manager_required
def templates(request):
    rows = WorkflowTemplate.objects.prefetch_related('departments').order_by('-updated_at')
    return render(request, 'workflow/templates.html', {'rows': rows})


@manager_required
def versions(request, pk):
    template = get_object_or_404(WorkflowTemplate, pk=pk)
    rows = template.versions.select_related('publisher')
    for version in rows:
        for field in version.config['fields']:
            field['type_name'] = FIELD_TYPES[field['type']]
    return render(request, 'workflow/versions.html', {'template': template, 'rows': rows})


@manager_required
@transaction.atomic
def designer(request, pk=None):
    template = WorkflowTemplate()
    if pk:
        template = get_object_or_404(WorkflowTemplate.objects.select_for_update(), pk=pk)
    latest = template.latest() if pk else None
    config = template.draft or (latest.config if latest else {})
    status = 200
    if request.method == 'POST':
        if request.POST.get('revision') != str(template.revision):
            return HttpResponse('模板已变化，请刷新后编辑。', status=409)
        try:
            config = read_design(request.POST)
            publish = request.POST.get('operation') == 'publish'
            if publish:
                check_design(config)
        except BusinessError as error:
            messages.error(request, error.message)
            status = error.status
        else:
            if publish or not latest:
                template.name = config['name'] or '未命名模板'
                template.description = config['description']
            template.draft = {} if publish else config
            template.revision += 1
            template.save()
            if publish:
                number = latest.number + 1 if latest else 1
                template.versions.create(number=number, config=config, publisher=request.user)
                template.departments.set(config['departments'])
                action = f'发布模板 V{number}'
            else:
                action = '保存模板草稿'
            Audit.objects.create(actor=request.user, action=action,
                                 target=f'template:{template.pk}', detail=config)
            messages.success(request, action + '成功。')
            return redirect('workflow_templates')
    return render(request, 'workflow/designer.html', {
        'template': template, 'config': config, 'latest': latest,
        'departments': Department.objects.filter(active=True).order_by('id'),
        'people': users(), 'types': FIELD_TYPES.items(),
    }, status=status)


@manager_required
@require_POST
@transaction.atomic
def toggle(request, pk):
    template = get_object_or_404(WorkflowTemplate.objects.select_for_update(), pk=pk)
    if request.POST.get('revision') != str(template.revision):
        return HttpResponse('模板已变化，请刷新后再操作。', status=409)
    latest = template.latest()
    if not latest:
        return HttpResponse('请先发布模板。', status=400)
    template.enabled = not template.enabled
    template.revision += 1
    template.save()
    action = '启用模板' if template.enabled else '停用模板'
    Audit.objects.create(actor=request.user, action=action, target=f'template:{pk}',
                         detail={'name': template.name, 'version': latest.number})
    messages.success(request, action + '成功。')
    return redirect('workflow_templates')
