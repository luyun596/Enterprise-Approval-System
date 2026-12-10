from django import forms
from django.contrib.auth.forms import UserCreationForm
from .models import User, Department

class RegisterForm(UserCreationForm):
 name=forms.CharField(label='姓名',max_length=80)
 email=forms.EmailField(label='邮箱')
 requested_department=forms.ModelChoiceField(label='申请加入部门',queryset=Department.objects.filter(active=True))
 class Meta:
  model=User
  fields=['username','name','email','requested_department','password1','password2']
 def clean_username(self):
  value=self.cleaned_data['username'].strip().lower()
  if User.objects.filter(username__iexact=value).exists(): raise forms.ValidationError('用户名已存在。')
  return value
 def clean_email(self):
  value=self.cleaned_data['email'].strip().lower()
  if User.objects.filter(email__iexact=value).exists(): raise forms.ValidationError('邮箱已存在。')
  return value

class ProfileForm(forms.ModelForm):
 class Meta:
  model=User
  fields=['name','email']
  labels={'email':'邮箱'}
 def clean_email(self):
  value=self.cleaned_data['email'].strip().lower()
  if User.objects.exclude(pk=self.instance.pk).filter(email__iexact=value).exists(): raise forms.ValidationError('邮箱已存在。')
  return value
