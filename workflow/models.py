from django.db import models

from approval.models import Application, Department, User


class WorkflowTemplate(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    departments = models.ManyToManyField(Department, db_table='workflow_template_department')
    enabled = models.BooleanField(default=False)
    draft = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'workflow_template'

    def latest(self):
        return self.versions.order_by('-number').first()


class TemplateVersion(models.Model):
    template = models.ForeignKey(WorkflowTemplate, on_delete=models.PROTECT, related_name='versions')
    number = models.PositiveIntegerField()
    config = models.JSONField()
    publisher = models.ForeignKey(User, on_delete=models.PROTECT)
    published_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'template_version'
        unique_together = [('template', 'number')]
        ordering = ['-number']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('已发布版本只读，请发布新版本。')
        super().save(*args, **kwargs)


class CustomSubmission(models.Model):
    application = models.OneToOneField(Application, on_delete=models.CASCADE, related_name='custom')
    version = models.ForeignKey(TemplateVersion, on_delete=models.PROTECT)
    answers = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'custom_submission'
