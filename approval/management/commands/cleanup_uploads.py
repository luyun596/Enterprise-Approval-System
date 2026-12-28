from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from approval.models import Attachment


class Command(BaseCommand):
    help = '查找超过24小时且数据库无引用的上传文件，使用 --apply 执行删除。'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        root = Path(settings.MEDIA_ROOT).resolve()
        uploads = root / 'uploads'
        cutoff = (timezone.now() - timedelta(hours=24)).timestamp()
        count = 0
        for file in uploads.rglob('*'):
            if not file.is_file() or file.is_symlink() or not file.resolve().is_relative_to(uploads):
                continue
            if file.stat().st_mtime >= cutoff:
                continue
            relative = file.relative_to(root).as_posix()
            if Attachment.objects.filter(file=relative).exists():
                continue
            self.stdout.write(relative)
            if options['apply']:
                file.unlink(missing_ok=True)
            count += 1
        self.stdout.write(f'无引用文件：{count}，执行删除：{options["apply"]}')
