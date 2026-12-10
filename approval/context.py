from .models import Notification

def navigation(request):
 if not request.user.is_authenticated: return {}
 return {'unread_count':Notification.objects.filter(recipient=request.user,read_at__isnull=True).count()}
