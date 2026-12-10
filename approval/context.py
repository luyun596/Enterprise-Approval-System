from .models import Notification
from .permissions import can_manage

def navigation(request):
 if not request.user.is_authenticated: return {}
 return {'unread_count':Notification.objects.filter(recipient=request.user,read_at__isnull=True).count(), 'can_manage':can_manage(request.user)}
