"""账号和管理表单，只接收允许修改的字段。"""
import hashlib
from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm, UsernameField
from django.core.cache import cache
from .models import User, Department, Role, ApproverAssignment


def normalize_username(value):
    return User.normalize_username(value).strip().lower()


class LoginForm(AuthenticationForm):
    username = UsernameField(label="用户名", max_length=150)
    error_messages = {
        "invalid_login": "用户名或密码错误，或账号已停用。",
        "inactive": "该账号已停用，请联系管理员。",
    }

    def clean_username(self):
        return normalize_username(self.cleaned_data["username"])

    def clean(self):
        # 单进程课程网站的简单失败限流；不信任客户端传入的代理IP。
        username = self.cleaned_data.get("username", "")
        address = self.request.META.get("REMOTE_ADDR", "") if self.request else ""
        key = "login-fail:" + hashlib.sha256((address + ":" + username).encode()).hexdigest()
        if cache.get(key, 0) >= 5:
            raise forms.ValidationError("登录失败次数过多，请5分钟后再试。")
        try:
            result = super().clean()
        except forms.ValidationError:
            if self.cleaned_data.get("username") and self.cleaned_data.get("password"):
                if not cache.add(key, 1, timeout=300):
                    try:
                        cache.incr(key)
                    except ValueError:
                        cache.set(key, 1, timeout=300)
            raise
        cache.delete(key)
        return result


class RegisterForm(UserCreationForm):
    username = UsernameField(label="用户名", max_length=150)
    name = forms.CharField(label="姓名", max_length=80)
    email = forms.EmailField(label="邮箱")
    requested_department = forms.ModelChoiceField(
        label="申请加入部门", queryset=Department.objects.filter(active=True)
    )

    class Meta:
        model = User
        fields = ["username", "name", "email", "requested_department", "password1", "password2"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ["password1", "password2"]:
            self.fields[field].widget.attrs["minlength"] = 8

    def clean_username(self):
        value = normalize_username(self.cleaned_data["username"])
        if User.objects.filter(username__iexact=value).exists():
            raise forms.ValidationError("用户名已存在。")
        return value

    def clean_email(self):
        value = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise forms.ValidationError("邮箱已存在。")
        return value


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["name", "email"]
        labels = {"email": "邮箱"}

    def clean_email(self):
        value = self.cleaned_data["email"].strip().lower()
        if User.objects.exclude(pk=self.instance.pk).filter(email__iexact=value).exists():
            raise forms.ValidationError("邮箱已存在。")
        return value


class UserAccessForm(forms.Form):
    user = forms.ModelChoiceField(label="用户", queryset=User.objects.all())
    department = forms.ModelChoiceField(label="部门", queryset=Department.objects.all(), required=False)
    confirmed = forms.BooleanField(label="部门已确认", required=False)
    active = forms.BooleanField(label="账号启用", required=False)
    manager = forms.BooleanField(label="系统管理权限", required=False)
    roles = forms.ModelMultipleChoiceField(label="角色", queryset=Role.objects.all(), required=False)

    def clean(self):
        data = super().clean()
        department = data.get("department")
        if data.get("confirmed") and (not department or not department.active):
            self.add_error("department", "确认用户时必须选择启用中的部门。")
        if data.get("manager") and not data.get("confirmed"):
            self.add_error("confirmed", "系统管理员必须先确认部门。")
        return data


class DepartmentForm(forms.Form):
    name = forms.CharField(label="部门名称", max_length=80)


class DepartmentStateForm(forms.Form):
    department = forms.ModelChoiceField(label="部门", queryset=Department.objects.all())
    active = forms.BooleanField(label="启用", required=False)


class AssignmentForm(forms.Form):
    purpose = forms.ChoiceField(label="审批职责", choices=ApproverAssignment.PURPOSES)
    department = forms.ModelChoiceField(label="部门", queryset=Department.objects.filter(active=True), required=False)
    primary = forms.ModelChoiceField(label="审批人", queryset=User.objects.filter(is_active=True, confirmed=True))
    alternate = forms.ModelChoiceField(label="替代人", queryset=User.objects.filter(is_active=True, confirmed=True), required=False)

    def clean(self):
        data = super().clean()
        if data.get("purpose") == "head" and not data.get("department"):
            self.add_error("department", "部门负责人必须指定部门。")
        if data.get("primary") and data.get("primary") == data.get("alternate"):
            self.add_error("alternate", "替代人不能与主审批人相同。")
        return data


class GrantForm(forms.Form):
    user = forms.ModelChoiceField(label="用户", queryset=User.objects.filter(is_active=True, confirmed=True))
    department = forms.ModelChoiceField(label="部门", queryset=Department.objects.filter(active=True), required=False)
    enterprise = forms.BooleanField(label="全企业查询范围", required=False)

    def clean(self):
        data = super().clean()
        if not data.get("enterprise") and not data.get("department"):
            self.add_error("department", "请选择部门或明确授予全企业查询范围。")
        return data
