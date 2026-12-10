from pathlib import Path
from datetime import datetime,timedelta,timezone
from django.conf import settings
from django.core.management.base import BaseCommand
from approval.models import Attachment
class Command(BaseCommand):
 help='删除超过24小时且数据库无引用的孤立附件；默认只预览，--apply才执行。'
 def add_arguments(self,parser): parser.add_argument('--apply',action='store_true')
 def handle(self,*args,**options):
  root=Path(settings.MEDIA_ROOT).resolve()
  used={str(Path(a.file.path).resolve()) for a in Attachment.objects.all()}
  cutoff=(datetime.now(timezone.utc)-timedelta(hours=24)).timestamp()
  count=0
  if root.exists():
   for file in root.rglob('*'):
    resolved=file.resolve()
    if file.is_file() and resolved.is_relative_to(root) and str(resolved) not in used and file.stat().st_mtime<cutoff:
     self.stdout.write(str(file.relative_to(root)))
     if options['apply']: file.unlink()
     count+=1
  self.stdout.write(f'无引用文件：{count}，执行删除：{options["apply"]}')
