from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils.html import format_html

from . import removal
from .models import (
    CallsignAuthority,
    CallsignAuthorization,
    LoginEvent,
    PolicyAcceptance,
    PolicyDocument,
    User,
    UserOffice,
    UserPhone,
    UserRemoval,
    UserSuspension,
)
from .roles import in_role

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
            user.is_staff = role == "administrator" or user.is_superuser
            user.modified_by = request.user
            user.save(update_fields=["is_staff", "modified_by", "modified_at"])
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


@admin.action(description="Suspend selected users (until lifted)…")
def suspend_users(modeladmin, request, queryset):
    """FR-109: asks for a reason, then suspends with no end (an administrator's choice; use
    a person's profile page for a timed suspension or a ban). Administrators are told."""
    from .suspension import SuspendError, suspend

    queryset = queryset.exclude(pk=request.user.pk)
    if request.POST.get("confirm"):
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "A reason is required to suspend.")
        else:
            count = 0
            for user in queryset.filter(is_active=True):
                try:
                    suspend(user, request.user, reason)
                    count += 1
                except SuspendError as exc:
                    messages.error(request, f"{user}: {exc}")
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
    """Lifts open suspensions and bans. A self-deactivated account stays deactivated:
    reactivate it in Config → Accounts → Deactivated accounts."""
    from .suspension import current, lift

    count = 0
    for user in queryset:
        open_ = current(user)
        if open_ is not None:
            lift(open_, request.user)
            count += 1
    messages.success(request, f"Lifted {count} suspension(s).")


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


@admin.action(description="Mark selected users as trained spotters")
def mark_trained(modeladmin, request, queryset):
    from .approval import set_trained_spotter

    users = queryset.filter(approval_status=User.Approval.APPROVED, trained_spotter_at__isnull=True)
    count = 0
    for user in users:
        set_trained_spotter(user, request.user, True)
        count += 1
    messages.success(request, f"Marked {count} user(s) as trained spotters.")


@admin.action(description="Unmark selected users as trained spotters")
def unmark_trained(modeladmin, request, queryset):
    from .approval import set_trained_spotter

    count = 0
    for user in queryset.filter(trained_spotter_at__isnull=False):
        set_trained_spotter(user, request.user, False)
        count += 1
    messages.success(request, f"Unmarked {count} user(s).")


class TrainedFilter(admin.SimpleListFilter):
    title = "trained spotter"
    parameter_name = "trained"

    def lookups(self, request, model_admin):
        return [("yes", "Trained spotter"), ("no", "Not marked")]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(trained_spotter_at__isnull=False)
        if self.value() == "no":
            return queryset.filter(trained_spotter_at__isnull=True)
        return queryset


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
        "trained",
        "is_active",
        "last_seen_at",
    ]
    list_filter = [
        "approval_status",
        TrainedFilter,
        RoleFilter,
        "is_active",
        "is_staff",
        "is_superuser",
    ]
    search_fields = ["username", "email", "first_name", "last_name", "callsign", "gmrs_callsign"]
    ordering = ["last_name", "first_name", "username"]
    actions = [
        approve_requests,
        make_administrator,
        make_moderator,
        make_standard,
        suspend_users,
        lift_suspension,
        mark_trained,
        unmark_trained,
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
        "trained_spotter_at",
        "trained_spotter_by",
        "created_by",
        "modified_by",
        "modified_at",
        "remove_link",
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
                    "dmr_id",
                    "radio_id",
                    "emergency_contact_name",
                    "emergency_contact_phone",
                    "spotter_training_first",
                    "spotter_training_latest",
                    "trained_spotter_at",
                    "trained_spotter_by",
                    "slack_user_id",
                    "age_attested_at",
                    "last_seen_at",
                ]
            },
        ),
        ("Record", {"fields": ["created_by", "modified_by", "modified_at", "remove_link"]}),
    ]

    @admin.display(description="Trained", boolean=True)
    def trained(self, obj):
        return obj.is_trained_spotter

    @admin.display(description="Remove account")
    def remove_link(self, obj):
        if obj is None or obj.pk is None:
            return "—"
        url = reverse("admin:accounts_user_remove", args=[obj.pk])
        return format_html('<a class="button" href="{}">Remove account…</a>', url)

    def has_delete_permission(self, request, obj=None):
        # Accounts are removed with "Remove account…" (FR-102/109), which also handles the
        # data they own; the generic delete would fail on it or leave it behind.
        return False

    def save_model(self, request, obj, form, change):
        if not change:
            obj.onboarding_step = "welcome"
            obj.created_by = request.user
        obj.modified_by = request.user
        super().save_model(request, obj, form, change)

    def get_urls(self):
        return [
            path(
                "<int:user_id>/remove/",
                self.admin_site.admin_view(self.remove_view),
                name="accounts_user_remove",
            ),
            *super().get_urls(),
        ]

    def remove_view(self, request, user_id):
        """FR-102 / FR-109: remove an account. Under 13 always deletes everything."""
        if not (request.user.is_superuser or in_role(request.user, "administrator")):
            messages.error(request, "Only administrators can remove accounts.")
            return redirect("admin:accounts_user_changelist")
        user = get_object_or_404(User, pk=user_id)
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Remove account",
            "target": user,
            "summary": removal.summary(user),
            "reasons": UserRemoval.Reason.choices,
            "modes": UserRemoval.Mode.choices,
            "form": request.POST,
        }
        try:
            removal.check(user, request.user)
        except removal.RemovalBlocked as exc:
            context["blocked"] = str(exc)
            return render(request, "admin/accounts/remove.html", context)
        if request.method == "POST":
            reason = request.POST.get("reason", "")
            mode = request.POST.get("mode", "")
            if reason == UserRemoval.Reason.UNDER_13:
                mode = UserRemoval.Mode.DELETE
            error = None
            if reason not in UserRemoval.Reason.values:
                error = "Pick a reason."
            elif mode not in UserRemoval.Mode.values:
                error = "Choose what happens to their data."
            elif reason == UserRemoval.Reason.OTHER and not request.POST.get("note", "").strip():
                error = "Say why (kept in the removal log)."
            elif request.POST.get("confirm", "").strip() != user.username:
                error = "Type the username exactly to confirm."
            if error:
                context["error"] = error
            else:
                try:
                    done = removal.remove_user(
                        user, request.user, reason, mode, request.POST.get("note", "")
                    )
                except removal.RemovalBlocked as exc:
                    context["error"] = str(exc)
                else:
                    text = f"Removed account #{done.former_user_id}: {done.get_mode_display()}."
                    if done.slack_deleted:
                        text += f" Deleted {done.slack_deleted} Slack post(s)."
                    if done.slack_left:
                        text += (
                            f" {done.slack_left} Slack post(s) couldn't be deleted automatically"
                            " (webhook mode or Slack refused); delete them by hand in the"
                            " spotter channel."
                        )
                    level = messages.WARNING if done.slack_left else messages.SUCCESS
                    messages.add_message(request, level, text)
                    return redirect("admin:accounts_user_changelist")
        return render(request, "admin/accounts/remove.html", context)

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


@admin.register(UserRemoval)
class UserRemovalAdmin(admin.ModelAdmin):
    """Read-only log of removed accounts (holds nothing about the person)."""

    list_display = [
        "removed_at",
        "former_user_id",
        "reason",
        "mode",
        "removed_by",
        "reports_deleted",
        "reports_anonymized",
        "slack_deleted",
        "slack_left",
    ]
    list_filter = ["reason", "mode"]
    readonly_fields = [f.name for f in UserRemoval._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class CallsignAuthorizationInline(admin.TabularInline):
    model = CallsignAuthorization
    fields = ["user", "starts_on", "ends_on", "note"]
    autocomplete_fields = ["user"]
    extra = 1


@admin.register(CallsignAuthority)
class CallsignAuthorityAdmin(admin.ModelAdmin):
    """Who may operate as a club or office callsign, and when (owner decision 2026-12-08)."""

    list_display = ["callsign", "mode", "trustee", "people"]
    search_fields = ["callsign", "trustee__callsign", "trustee__username"]
    autocomplete_fields = ["trustee", "backup_trustees"]
    fields = ["callsign", "mode", "trustee", "backup_trustees", "notes"]
    inlines = [CallsignAuthorizationInline]

    @admin.display(description="People listed")
    def people(self, obj):
        return obj.entries.count()

    def save_model(self, request, obj, form, change):
        obj.callsign = obj.callsign.strip().upper()
        if not change:
            obj.created_by = request.user
        obj.modified_by = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        for row in formset.save(commit=False):
            if not row.pk:
                row.created_by = request.user
            row.modified_by = request.user
            row.save()
        for row in formset.deleted_objects:
            row.delete()
