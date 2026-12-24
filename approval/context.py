from django.db.models import Count, Max, Q

from .models import Notification
from .permissions import can_manage


def navigation(request):
    if not request.user.is_authenticated:
        return {}
    counts = Notification.objects.filter(recipient=request.user).aggregate(
        unread_count=Count('id', filter=Q(read_at__isnull=True)),
        notification_cursor=Max('id'),
    )
    counts['notification_cursor'] = counts['notification_cursor'] or 0
    return {**counts, 'can_manage': can_manage(request.user)}
