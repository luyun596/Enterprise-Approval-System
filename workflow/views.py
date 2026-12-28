import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from approval.attachments import TYPES, check_quota, check_upload
from approval.models import Application, Attachment
from approval.permissions import can_apply
from approval.services import BusinessError, optional_text
from .models import CustomSubmission, WorkflowTemplate
from .services import check_answers, compatible_answers, current_version, field_rows


@login_required
def available(request):
    rows = WorkflowTemplate.objects.none()
    if can_apply(request.user):
        rows = WorkflowTemplate.objects.filter(
            enabled=True, departments=request.user.department, versions__isnull=False
        ).distinct().order_by('name')
    return render(request, 'workflow/available.html', {'rows': rows})


@transaction.atomic
def new_draft(request, template_id, source=None):
    try:
        version = current_version(template_id, request.user)
    except WorkflowTemplate.DoesNotExist:
        raise Http404
    except BusinessError as error:
        return HttpResponse(error.message, status=error.status)
    answers = {}
    if source:
        answers = compatible_answers(source.custom, version, copy=True)
        messages.info(request, '已按最新版本复制相同标识及类型的字段，请复核内容并重新上传附件。')
    app = Application.objects.create(
        kind='custom', title=version.config['name'], applicant=request.user,
        department=request.user.department, source=source)
    app.number = f'AP{timezone.localdate():%Y%m%d}-{app.pk:06d}'
    app.save(update_fields=['number'])
    CustomSubmission.objects.create(application=app, version=version, answers=answers)
    return redirect('edit', pk=app.pk)


@login_required
@require_POST
def create(request, pk):
    return new_draft(request, pk)


def save_files(request, app, fields, answers):
    keep = []
    uploads = []
    for field in fields:
        if field['type'] != 'file':
            continue
        key = field['key']
        file = request.FILES.get('field_' + key)
        if file or request.POST.get('remove_' + key):
            answers.pop(key, None)
        if file:
            suffix, digest = check_upload(file)
            uploads.append((key, file, suffix, digest))
        elif key in answers:
            keep.append(answers[key])
    app.attachments.exclude(pk__in=keep).delete()
    for key, file, suffix, digest in uploads:
        check_quota(app, file.size)
        attachment = Attachment(application=app, uploader=request.user, original_name=file.name,
                                mime=TYPES[suffix], size=file.size, sha256=digest)
        attachment.file.save(uuid.uuid4().hex + suffix, file)
        answers[key] = attachment.pk


@transaction.atomic
def save_draft(request, pk):
    app = get_object_or_404(Application.objects.select_for_update(), pk=pk, applicant=request.user)
    if app.status != 'DRAFT' or str(app.version) != request.POST.get('version'):
        raise BusinessError('草稿已变化，请刷新后重新编辑。', 409)
    submission = app.custom
    version = current_version(submission.version.template_id, request.user)
    if request.POST.get('template_version') != str(version.pk):
        raise BusinessError('模板已更新，请刷新后核对新字段。', 409)

    fields = version.config['fields']
    answers = compatible_answers(submission, version)
    for field in fields:
        if field['type'] != 'file':
            key = field['key']
            answers[key] = optional_text(request.POST.get('field_' + key), field['label'], 5000)
    save_files(request, app, fields, answers)
    check_answers(app, fields, answers, submitting=False)
    submission.version = version
    submission.answers = answers
    submission.save()
    app.title = version.config['name']
    app.department = request.user.department
    app.version += 1
    app.save()


def edit(request, app):
    submission = app.custom
    template = submission.version.template
    version = template.latest()
    if not can_apply(request.user) or not template.departments.filter(pk=request.user.department_id).exists():
        return HttpResponse('当前部门不能使用此模板。', status=403)
    if not template.enabled:
        return HttpResponse('此模板已停用，草稿仍保留。', status=409)
    fields = version.config['fields']
    answers = compatible_answers(submission, version)
    status = 200
    if request.method == 'POST':
        try:
            save_draft(request, app.pk)
        except (BusinessError, OSError) as error:
            if isinstance(error, OSError):
                error = BusinessError('附件保存失败，请稍后再试。', 503)
            if error.status == 409:
                return HttpResponse(error.message, status=409)
            messages.error(request, error.message)
            status = error.status
            for field in fields:
                if field['type'] != 'file':
                    key = field['key']
                    answers[key] = request.POST.get('field_' + key, '')
            if request.FILES:
                messages.warning(request, '保存失败，请重新选择本次上传的附件。')
        else:
            messages.success(request, '草稿已保存。')
            return redirect('detail' if request.POST.get('next') == 'detail' else 'edit', pk=app.pk)
    return render(request, 'workflow/fill.html', {
        'app': app, 'version': version, 'old_version': submission.version,
        'rows': field_rows(app, fields, answers),
    }, status=status)
