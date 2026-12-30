import uuid
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsStaffOrAdmin
from core.utils.stores import is_global_admin, resolve_user_tenant_id
from saas.models import SupportTicket, SupportTicketMessage
from saas.views import IsPlatformOwner
from warehouse.models import Store, Tenant


class SupportTicketMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    sender_role = serializers.CharField(source='sender.role', read_only=True)

    class Meta:
        model = SupportTicketMessage
        fields = ['id', 'sender', 'sender_name', 'sender_role', 'is_staff_reply', 'body', 'created_at']

    def get_sender_name(self, obj):
        if obj.is_staff_reply:
            return obj.sender.name or 'ExiDash Support'
        return obj.sender.name or obj.sender.email or obj.sender.phone


class SupportTicketListSerializer(serializers.ModelSerializer):
    tenant_name = serializers.CharField(source='tenant.name', read_only=True)
    tenant_slug = serializers.CharField(source='tenant.slug', read_only=True)
    store_name = serializers.CharField(source='store.name', read_only=True, default='')
    created_by_name = serializers.SerializerMethodField()
    created_by_phone = serializers.CharField(source='created_by.phone', read_only=True, default='')
    created_by_email = serializers.CharField(source='created_by.email', read_only=True, default='')
    messages_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = SupportTicket
        fields = [
            'id', 'ticket_number', 'tenant', 'tenant_name', 'tenant_slug',
            'store', 'store_name', 'created_by', 'created_by_name',
            'created_by_phone', 'created_by_email',
            'assigned_to', 'subject', 'category', 'priority', 'status',
            'messages_count', 'last_reply_at', 'resolved_at', 'created_at', 'updated_at',
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.name or obj.created_by.email or obj.created_by.phone


class SupportTicketDetailSerializer(SupportTicketListSerializer):
    messages = SupportTicketMessageSerializer(many=True, read_only=True)

    class Meta(SupportTicketListSerializer.Meta):
        fields = SupportTicketListSerializer.Meta.fields + ['messages']


def _next_ticket_number():
    now = timezone.localtime(timezone.now())
    return f"SUP-{now.strftime('%Y%m')}-{uuid.uuid4().hex[:5].upper()}"


def _resolve_tenant_for_ticket(user):
    tid = resolve_user_tenant_id(user)
    if not tid and is_global_admin(user):
        default_t = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
        tid = default_t.id if default_t else None
    return tid


class TenantSupportTicketsView(APIView):
    """
    Business owners / staff can view and open support tickets scoped strictly to their own tenant.
    GET / POST /api/saas/support/tickets/
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        tid = _resolve_tenant_for_ticket(request.user)
        if not tid:
            return Response({'tickets': [], 'open_count': 0})

        qs = (
            SupportTicket.objects.filter(tenant_id=tid)
            .select_related('tenant', 'store', 'created_by')
            .annotate(messages_count=Count('messages'))
            .order_by('-last_reply_at', '-id')
        )
        status_param = (request.query_params.get('status') or '').strip().upper()
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        open_count = SupportTicket.objects.filter(
            tenant_id=tid,
            status__in=('OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER'),
        ).count()
        return Response({
            'tickets': SupportTicketListSerializer(qs[:100], many=True).data,
            'open_count': open_count,
        })

    def post(self, request):
        tid = _resolve_tenant_for_ticket(request.user)
        if not tid:
            return Response({'error': 'No tenant workspace linked to your account.'}, status=status.HTTP_400_BAD_REQUEST)

        subject = str(request.data.get('subject') or '').strip()
        body = str(request.data.get('message') or request.data.get('body') or '').strip()
        category = str(request.data.get('category') or 'TECHNICAL').strip().upper()
        priority = str(request.data.get('priority') or 'MEDIUM').strip().upper()

        if len(subject) < 4:
            return Response({'error': 'Please provide a short subject (at least 4 characters).'}, status=status.HTTP_400_BAD_REQUEST)
        if len(body) < 8:
            return Response({'error': 'Please describe the issue or request (at least 8 characters).'}, status=status.HTTP_400_BAD_REQUEST)

        valid_cats = dict(SupportTicket.CATEGORY_CHOICES)
        valid_prios = dict(SupportTicket.PRIORITY_CHOICES)
        if category not in valid_cats:
            category = 'OTHER'
        if priority not in valid_prios:
            priority = 'MEDIUM'

        store = None
        raw_store_id = request.data.get('store_id') or getattr(request.user, 'store_id', None)
        if raw_store_id and str(raw_store_id).isdigit():
            store = Store.objects.filter(id=int(raw_store_id), tenant_id=tid).first()

        now = timezone.now()
        with transaction.atomic():
            ticket = SupportTicket.objects.create(
                ticket_number=_next_ticket_number(),
                tenant_id=tid,
                store=store,
                created_by=request.user,
                subject=subject[:200],
                category=category,
                priority=priority,
                status='OPEN',
                last_reply_at=now,
            )
            SupportTicketMessage.objects.create(
                ticket=ticket,
                sender=request.user,
                is_staff_reply=False,
                body=body,
            )

        try:
            from saas.notifications import create_platform_event_notification
            create_platform_event_notification(
                tenant=ticket.tenant,
                notif_type='NEW_TICKET',
                severity='URGENT' if priority == 'URGENT' else 'WARNING',
                title=f'Support ticket {ticket.ticket_number}: {ticket.subject}',
                message=f'{ticket.tenant.name} ({category}, {priority}): {body[:300]}',
                dedup_key=f'ticket:{ticket.id}',
                initial_status='UNREAD',
                send_email=True,
            )
        except Exception:
            pass

        ticket = (
            SupportTicket.objects.filter(id=ticket.id)
            .select_related('tenant', 'store', 'created_by')
            .prefetch_related('messages__sender')
            .annotate(messages_count=Count('messages'))
            .first()
        )
        return Response(SupportTicketDetailSerializer(ticket).data, status=status.HTTP_201_CREATED)


class TenantSupportTicketDetailView(APIView):
    permission_classes = [IsStaffOrAdmin]

    def get(self, request, pk):
        tid = _resolve_tenant_for_ticket(request.user)
        ticket = (
            SupportTicket.objects.filter(id=pk, tenant_id=tid)
            .select_related('tenant', 'store', 'created_by')
            .prefetch_related('messages__sender')
            .annotate(messages_count=Count('messages'))
            .first()
        )
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(SupportTicketDetailSerializer(ticket).data)


class TenantSupportTicketReplyView(APIView):
    permission_classes = [IsStaffOrAdmin]

    def post(self, request, pk):
        tid = _resolve_tenant_for_ticket(request.user)
        ticket = SupportTicket.objects.filter(id=pk, tenant_id=tid).first()
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)

        body = str(request.data.get('message') or request.data.get('body') or '').strip()
        if not body:
            return Response({'error': 'Reply message cannot be empty.'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        with transaction.atomic():
            msg = SupportTicketMessage.objects.create(
                ticket=ticket,
                sender=request.user,
                is_staff_reply=False,
                body=body,
            )
            ticket.last_reply_at = now
            if ticket.status in ('WAITING_CUSTOMER', 'RESOLVED', 'CLOSED'):
                ticket.status = 'OPEN'
                ticket.resolved_at = None
            ticket.save(update_fields=['last_reply_at', 'status', 'resolved_at', 'updated_at'])

        return Response({
            'message': SupportTicketMessageSerializer(msg).data,
            'status': ticket.status,
        }, status=status.HTTP_201_CREATED)


class TenantSupportTicketCloseView(APIView):
    permission_classes = [IsStaffOrAdmin]

    def post(self, request, pk):
        tid = _resolve_tenant_for_ticket(request.user)
        ticket = SupportTicket.objects.filter(id=pk, tenant_id=tid).first()
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)
        ticket.status = 'CLOSED'
        if not ticket.resolved_at:
            ticket.resolved_at = timezone.now()
        ticket.save(update_fields=['status', 'resolved_at', 'updated_at'])
        return Response({'id': ticket.id, 'status': ticket.status})


class PlatformSupportTicketsView(APIView):
    """ExiDash Platform Support Console: view and triage tickets across all tenants."""
    permission_classes = [IsPlatformOwner]

    def get(self, request):
        qs = (
            SupportTicket.objects.all()
            .select_related('tenant', 'store', 'created_by')
            .annotate(messages_count=Count('messages'))
            .order_by('-last_reply_at', '-id')
        )
        status_param = (request.query_params.get('status') or '').strip().upper()
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)
        prio_param = (request.query_params.get('priority') or '').strip().upper()
        if prio_param and prio_param != 'ALL':
            qs = qs.filter(priority=prio_param)
        tenant_id = request.query_params.get('tenant_id')
        if tenant_id and str(tenant_id).isdigit():
            qs = qs.filter(tenant_id=int(tenant_id))
        q = (request.query_params.get('q') or '').strip()
        if q:
            qs = qs.filter(
                Q(ticket_number__icontains=q)
                | Q(subject__icontains=q)
                | Q(tenant__name__icontains=q)
                | Q(created_by__name__icontains=q)
                | Q(created_by__email__icontains=q)
                | Q(created_by__phone__icontains=q)
            )

        all_qs = SupportTicket.objects.all()
        summary = {
            'open_count': all_qs.filter(status='OPEN').count(),
            'in_progress_count': all_qs.filter(status='IN_PROGRESS').count(),
            'waiting_count': all_qs.filter(status='WAITING_CUSTOMER').count(),
            'urgent_count': all_qs.filter(priority='URGENT', status__in=('OPEN', 'IN_PROGRESS')).count(),
            'resolved_count': all_qs.filter(status__in=('RESOLVED', 'CLOSED')).count(),
        }
        return Response({
            'tickets': SupportTicketListSerializer(qs[:200], many=True).data,
            'summary': summary,
        })


class PlatformSupportTicketDetailView(APIView):
    permission_classes = [IsPlatformOwner]

    def get(self, request, pk):
        ticket = (
            SupportTicket.objects.filter(id=pk)
            .select_related('tenant', 'store', 'created_by')
            .prefetch_related('messages__sender')
            .annotate(messages_count=Count('messages'))
            .first()
        )
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(SupportTicketDetailSerializer(ticket).data)

    def patch(self, request, pk):
        ticket = SupportTicket.objects.filter(id=pk).first()
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)

        fields = ['updated_at']
        new_status = str(request.data.get('status') or '').strip().upper()
        if new_status and new_status in dict(SupportTicket.STATUS_CHOICES):
            ticket.status = new_status
            fields.append('status')
            if new_status in ('RESOLVED', 'CLOSED') and not ticket.resolved_at:
                ticket.resolved_at = timezone.now()
                fields.append('resolved_at')
            elif new_status in ('OPEN', 'IN_PROGRESS', 'WAITING_CUSTOMER'):
                ticket.resolved_at = None
                fields.append('resolved_at')

        new_prio = str(request.data.get('priority') or '').strip().upper()
        if new_prio and new_prio in dict(SupportTicket.PRIORITY_CHOICES):
            ticket.priority = new_prio
            fields.append('priority')

        if request.data.get('assign_me'):
            ticket.assigned_to = request.user
            fields.append('assigned_to')

        ticket.save(update_fields=fields)
        return Response({'id': ticket.id, 'status': ticket.status, 'priority': ticket.priority})


class PlatformSupportTicketReplyView(APIView):
    permission_classes = [IsPlatformOwner]

    def post(self, request, pk):
        ticket = SupportTicket.objects.filter(id=pk).first()
        if not ticket:
            return Response({'error': 'Support ticket not found.'}, status=status.HTTP_404_NOT_FOUND)

        body = str(request.data.get('message') or request.data.get('body') or '').strip()
        if not body:
            return Response({'error': 'Reply message cannot be empty.'}, status=status.HTTP_400_BAD_REQUEST)

        next_status = str(request.data.get('status') or 'WAITING_CUSTOMER').strip().upper()
        if next_status not in dict(SupportTicket.STATUS_CHOICES):
            next_status = 'WAITING_CUSTOMER'

        now = timezone.now()
        with transaction.atomic():
            msg = SupportTicketMessage.objects.create(
                ticket=ticket,
                sender=request.user,
                is_staff_reply=True,
                body=body,
            )
            ticket.last_reply_at = now
            ticket.status = next_status
            if not ticket.assigned_to_id:
                ticket.assigned_to = request.user
            if next_status in ('RESOLVED', 'CLOSED') and not ticket.resolved_at:
                ticket.resolved_at = now
            ticket.save(update_fields=['last_reply_at', 'status', 'assigned_to', 'resolved_at', 'updated_at'])

        return Response({
            'message': SupportTicketMessageSerializer(msg).data,
            'status': ticket.status,
        }, status=status.HTTP_201_CREATED)
