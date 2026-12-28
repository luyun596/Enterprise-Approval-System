"""私有附件的上传、预览、下载与草稿删除。"""
import hashlib
import re
import uuid
from pathlib import Path

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Sum
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST, require_safe
from PIL import Image

from .models import Application, Attachment
from .services import BusinessError, visible_applications


MIB = 1024 * 1024
TYPES = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.pdf': 'application/pdf'}


def check_upload(file):
    if not file or not file.size:
        raise BusinessError('请选择非空文件。')
    if file.size > 10 * MIB:
        raise BusinessError('单个文件不能超过 10 MiB。', 413)
    name = file.name
    suffix = Path(name).suffix.lower()
    if (not name.strip() or re.search(r'[/\\:\x00-\x1f]', name) or '..' in name
            or re.search(r'\.(exe|bat|cmd|com|sh|js|html?|php|ps1|vbs|scr|msi|pdf|jpe?g|png)\.', name, re.I)):
        raise BusinessError('文件名含路径或可疑的双扩展名，请重命名后重新上传。')
    if suffix not in TYPES or file.content_type != TYPES[suffix]:
        raise BusinessError('只支持 JPEG、PNG、PDF，文件类型须与扩展名一致。')
    try:
        if suffix == '.pdf':
            header = file.read(8)
            file.seek(max(0, file.size - 1024))
            if not re.fullmatch(rb'%PDF-[12]\.\d', header) or b'%%EOF' not in file.read():
                raise ValueError
        else:
            with Image.open(file) as image:
                if image.format != ('PNG' if suffix == '.png' else 'JPEG'):
                    raise ValueError
                image.verify()
            file.seek(0)
            with Image.open(file) as image:
                image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise BusinessError('文件内容损坏或与类型不符，请重新选择。')
    file.seek(0)
    digest = hashlib.sha256()
    for chunk in file.chunks():
        digest.update(chunk)
    file.seek(0)
    return suffix, digest.hexdigest()


def check_quota(app, size):
    used = app.attachments.aggregate(count=Count('pk'), size=Sum('size'))
    if used['count'] >= 20:
        raise BusinessError('每张申请最多上传 20 个附件。')
    if (used['size'] or 0) + size > 50 * MIB:
        raise BusinessError('每张申请的附件合计不能超过 50 MiB。', 413)


def check_draft(request, app):
    if app.kind == 'custom':
        raise BusinessError('请通过自定义表单中的附件字段添加或移除附件。')
    version = request.POST.get('version')
    if app.status != 'DRAFT' or (version is not None and version != str(app.version)):
        raise BusinessError('草稿已变化，请刷新页面后重试。', 409)


@login_required
@require_POST
def upload(request, pk):
    app = get_object_or_404(Application, pk=pk, applicant=request.user, status='DRAFT')
    key = f'upload:{request.user.pk}'
    cache.add(key, 0, 60)
    if cache.incr(key) > 60:
        return JsonResponse({'error': '上传过于频繁，请稍后重试。'}, status=429)
    try:
        check_draft(request, app)
        file = request.FILES.get('file')
        suffix, digest = check_upload(file)
        check_quota(app, file.size)
        attachment = Attachment(application=app, uploader=request.user, original_name=file.name,
                                mime=TYPES[suffix], size=file.size, sha256=digest)
        # 写文件期间不占用申请锁。并发上传时，以锁内再次核对的容量为准。
        attachment.file.save(uuid.uuid4().hex + suffix, file, save=False)
        with transaction.atomic():
            app = get_object_or_404(Application.objects.select_for_update(), pk=pk, applicant=request.user)
            check_draft(request, app)
            check_quota(app, file.size)
            attachment.save()
            app.version += 1
            app.save(update_fields=['version', 'updated_at'])
    except BusinessError as error:
        return JsonResponse({'error': error.message}, status=error.status)
    except OSError:
        return JsonResponse({'error': '附件保存失败，请稍后重试。'}, status=503)
    return JsonResponse({'id': attachment.pk, 'name': attachment.original_name,
                         'size': attachment.size, 'version': app.version})


@login_required
@require_safe
def download(request, pk, preview=False):
    visible = visible_applications(request.user).order_by().values('pk')
    attachment = get_object_or_404(Attachment, pk=pk, application_id__in=visible)
    try:
        response = FileResponse(attachment.file.open('rb'), as_attachment=not preview,
                                filename=attachment.original_name, content_type=attachment.mime)
    except FileNotFoundError:
        return HttpResponse('找不到附件，请联系管理员。', status=404)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response


@login_required
@require_POST
@transaction.atomic
def delete_file(request, pk):
    attachment = get_object_or_404(Attachment, pk=pk, application__applicant=request.user)
    app = get_object_or_404(Application.objects.select_for_update(), pk=attachment.application_id)
    try:
        check_draft(request, app)
    except BusinessError as error:
        return JsonResponse({'error': error.message}, status=error.status)
    # 立即清除已保存的明细关联，物理文件由清理命令延时处理。
    for key in ('items', 'quotes'):
        for row in app.payload.get(key, []):
            if pk in row.get('files', []):
                row['files'].remove(pk)
    attachment.delete()
    app.version += 1
    app.save(update_fields=['payload', 'version', 'updated_at'])
    return JsonResponse({'version': app.version})
