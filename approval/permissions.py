"""基础权限判断，供页面和业务服务共同使用。"""
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse


def can_manage(user):
    return bool(user.is_authenticated and user.is_active and user.confirmed and user.manager)


def can_apply(user):
    return bool(
        user.is_authenticated and user.is_active and user.confirmed
        and user.department_id and user.department.active
    )


def manager_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not can_manage(request.user):
            return HttpResponse("没有系统管理权限。", status=403)
        return view(request, *args, **kwargs)
    return wrapped
