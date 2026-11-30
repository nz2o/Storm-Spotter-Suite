from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db import transaction
from django.shortcuts import render
from django.utils import timezone

from .models import (
    LoginEvent,
    PolicyAcceptance,
    PolicyDocument,
    User,
    UserOffice,
    UserPhone,
    UserSuspension,
)

ROLES = ["administrator", "moderator", "standard"]


class PhoneInline(admin.TabularInline):
    model = UserPhone
    fk_name = "user"
    extra = 0
    fields = ["number", "kind", "is_primary"]


class OfficeInline(admin.TabularInline):
    model = UserOffice
    extra = 0
    fields = ["office", "is_primary"]
    verbose_name = "CWA"
    verbose_name_plural = "CWAs"


class ReadOnlyInline(admin.TabularInline):
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class AcceptanceInline(ReadOnlyInline):
    model = PolicyAcceptance
    fields = readonly_fields = ["document", "accepted_at", "ip_address"]
    verbose_name_plural = "Policy agreements"


class SuspensionInline(ReadOnlyInline):
    model = UserSuspension
    fk_name = "user"
    fields = readonly_fields = ["reason", "suspended_at", "suspended_by", "lifted_at", "lifted_by"]


class RoleFilter(admin.SimpleListFilter):
    title = "role"
    parameter_name = "role"

    def lookups(self, request, model_admin):
        return [(r, r.title()) for r in ROLES] + [("none", "No role")]

    def queryset(self, request, queryset):
        if self.value() == "none":
            return queryset.filter(groups__isnull=True)
        if self.value():
            return queryset.filter(groups__name=self.value())
        return queryset


def _set_role(modeladmin, request, queryset, role):
    groups = {g.name: g for g in Group.objects.filter(name__in=ROLES)}
    with transaction.atomic():
        for user in queryset:
            user.groups.remove(*groups.values())
            user.groups.add(groups[role])
            # Administrators get the admin panel; others lose it (superusers keep it).
            staff = role == "administrator" or user.is_superuser
            if user.is_staff != staff:
                user.is_staff = staff
                user.save(update_fields=["is_staff", "modified_at"])
    messages.success(request, f"{queryset.count()} user(s) set to {role}.")


@admin.action(description="Set role: administrator (admin panel access)")
def make_administrator(modeladmin, request, queryset):
    _set_role(modeladmin, request, queryset, "administrator")


@admin.action(description="Set role: moderator")
def make_moderator(modeladmin, request, queryset):
    _set_role(modeladmin, request, queryset, "moderator")


@admin.action(description="Set role: standard")
def make_standard(modeladmin, request, queryset):
    _set_role(modeladmin, request, queryset, "standard")


@admin.action(description="Suspend selected users…")
def suspend_users(modeladmin, request, queryset):
    """FR-109: asks for a reason, then deactivates. Inactive users are signed out on their
    next request (Django's backends refuse inactive users)."""
    queryset = queryset.exclude(pk=request.user.pk)
    if request.POST.get("confirm"):
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "A reason is required to suspend.")
        else:
            now, count = timezone.now(), 0
            with transaction.atomic():
                for user in queryset.filter(is_active=True):
                    UserSuspension.objects.create(
                        user=user, reason=reason, suspended_at=now, suspended_by=request.user
                    )
                    user.is_active = False
                    user.save(update_fields=["is_active", "modified_at"])
                    count += 1
            messages.success(request, f"Suspended {count} user(s).")
            return None
    return render(
        request,
        "admin/accounts/suspend.html",
        {
            **modeladmin.admin_site.each_context(request),
            "users": queryset,
            "action": "suspend_users",
            "title": "Suspend users",
            "opts": modeladmin.model._meta,
        },
    )


@admin.action(description="Lift suspension of selected users")
def lift_suspension(modeladmin, request, queryset):
    now, count = timezone.now(), 0
    with transaction.atomic():
        for user in queryset.filter(is_active=False):
            UserSuspension.objects.filter(user=user, lifted_at__isnull=True).update(
                lifted_at=now, lifted_by=request.user
            )
            user.is_active = True
            user.save(update_fields=["is_active", "modified_at"])
            count += 1
    messages.success(request, f"Reinstated {count} user(s).")


@admin.action(description="Approve selected account requests")
def approve_requests(modeladmin, request, queryset):
    from .approval import approve

    count = 0
    for user in queryset.filter(approval_status=User.Approval.PENDING):
        approve(user, request.user)
        count += 1
    messages.success(
        request,
        f"Approved {count} request(s). To reject one, use Config → Accounts (needs a reason).",
    )


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = [
        "username",
        "email",
        "first_name",
        "last_name",
        "callsign",
        "roles",
        "approval_status",
        "is_active",
        "last_seen_at",
    ]
    list_filter = ["approval_status", RoleFilter, "is_active", "is_staff", "is_superuser"]
    search_fields = ["username", "email", "first_name", "last_name", "callsign", "gmrs_callsign"]
    ordering = ["last_name", "first_name", "username"]
    actions = [
        approve_requests,
        make_administrator,
        make_moderator,
        make_standard,
        suspend_users,
        lift_suspension,
    ]
    inlines = [PhoneInline, OfficeInline, AcceptanceInline, SuspensionInline]
    readonly_fields = [
        "last_login",
        "date_joined",
        "last_seen_at",
        "age_attested_at",
        "slack_user_id",
        "approval_status",
        "approval_decided_by",
        "approval_decided_at",
        "approval_note",
    ]
    fieldsets = [
        *BaseUserAdmin.fieldsets,
        (
            "Account approval",
            {
                "fields": [
                    "approval_status",
                    "approval_decided_by",
                    "approval_decided_at",
                    "approval_note",
                ]
            },
        ),
        (
            "Spotter profile",
            {
                "fields": [
                    "callsign",
                    "gmrs_callsign",
                    "emergency_contact_name",
                    "emergency_contact_phone",
                    "spotter_training_first",
                    "spotter_training_latest",
                    "slack_user_id",
                    "age_attested_at",
                    "last_seen_at",
                ]
            },
        ),
    ]

    @admin.display(description="Roles")
    def roles(self, obj):
        return ", ".join(g.name for g in obj.groups.all()) or "—"

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("groups")


@admin.register(LoginEvent)
class LoginEventAdmin(admin.ModelAdmin):
    list_display = [
        "occurred_at",
        "event_type",
        "user",
        "auth_method",
        "attempted_identifier",
        "ip_address",
    ]
    list_filter = ["event_type", "auth_method"]
    search_fields = ["user__username", "user__email", "attempted_identifier", "ip_address"]
    date_hierarchy = "occurred_at"
    list_select_related = ["user"]
    ordering = ["-occurred_at"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PolicyDocument)
class PolicyDocumentAdmin(admin.ModelAdmin):
    list_display = ["slug", "version", "title", "effective_at", "is_current"]
    list_filter = ["slug", "is_current"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
