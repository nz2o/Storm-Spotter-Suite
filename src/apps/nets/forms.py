"""The net schedule form (owner request 2026-12-08)."""

from django import forms

from apps.accounts import callsigns
from apps.alerts.models import Office
from apps.core import timezones

from .models import NetSchedule, NetType, Organization, Repeater
from .schedules import ORDINALS, WEEKDAYS


class DateInput(forms.DateInput):
    input_type = "date"


class TimeInput(forms.TimeInput):
    input_type = "time"


class ScheduleForm(forms.ModelForm):
    ncs_who = forms.CharField(
        label="Planned NCS", required=False,
        help_text="Callsign or username. Needed to open the net by itself on standby.",
    )  # fmt: skip
    weekdays = forms.TypedMultipleChoiceField(
        choices=list(enumerate(WEEKDAYS)), coerce=int, required=False,
        widget=forms.CheckboxSelectMultiple, label="Days (weekly)",
    )  # fmt: skip
    month_week = forms.TypedChoiceField(
        choices=[("", "Same as the first date")] + [(k, v) for k, v in ORDINALS.items()],
        coerce=int, empty_value=None, required=False, label="Which weekday (monthly by weekday)",
    )  # fmt: skip

    field_order = [
        "name", "service", "net_type", "organization", "ncs_who", "ncs_callsign",
        "start_date", "start_time", "duration_minutes", "time_zone", "recurrence", "weekdays",
        "month_week", "ends_on", "at_start", "remind_minutes", "remind_stream", "offices",
        "repeaters", "notes", "is_active",
    ]  # fmt: skip

    class Meta:
        model = NetSchedule
        fields = [
            "name", "service", "net_type", "organization", "offices", "repeaters",
            "ncs_callsign", "start_date", "start_time", "duration_minutes", "time_zone",
            "recurrence", "weekdays", "month_week", "ends_on", "at_start", "remind_minutes",
            "remind_stream", "notes", "is_active",
        ]  # fmt: skip
        widgets = {
            "start_date": DateInput(),
            "ends_on": DateInput(),
            "start_time": TimeInput(),
            "offices": forms.CheckboxSelectMultiple,
            "repeaters": forms.CheckboxSelectMultiple,
            "notes": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "duration_minutes": "Length (minutes)",
            "remind_minutes": "Slack reminder (minutes before)",
            "remind_stream": "Reminder goes to",
            "is_active": "Scheduled (untick to pause it)",
            "at_start": "At the start time",
            "offices": "Area (CWAs)",
        }
        help_texts = {
            "remind_minutes": "Blank: no reminder.",
            "remind_stream": "The Slack channel of this relay stream (Config → Slack Streams).",
            "offices": "None ticked: all the site's CWAs.",
        }

    def __init__(self, *args, **kwargs):
        from apps.slack.models import RelayStream

        super().__init__(*args, **kwargs)
        self.fields["net_type"].queryset = NetType.objects.filter(is_active=True)
        self.fields["organization"].queryset = Organization.objects.filter(is_active=True)
        self.fields["offices"].queryset = Office.objects.filter(is_selected=True)
        self.fields["offices"].label_from_instance = lambda o: f"{o.code} · {o.name}"
        self.fields["repeaters"].queryset = Repeater.objects.filter(is_active=True)
        self.fields["repeaters"].label_from_instance = lambda r: f"{r.callsign} · {r.summary}"
        self.fields["remind_stream"].queryset = RelayStream.objects.all()
        self.fields["time_zone"] = forms.ChoiceField(
            choices=timezones.US_ZONES, initial=timezones.DEFAULT, label="Time zone"
        )
        if self.instance.pk and self.instance.ncs:
            ncs = self.instance.ncs
            self.fields["ncs_who"].initial = ncs.callsign or ncs.username

    def clean(self):
        data = super().clean()
        who = (data.get("ncs_who") or "").strip()
        self.ncs = None
        if who:
            try:
                self.ncs = callsigns.find_user(who)
            except ValueError as exc:
                self.add_error("ncs_who", str(exc))
        if data.get("at_start") == NetSchedule.AtStart.STANDBY and not who:
            self.add_error("ncs_who", "Opening it by itself needs a planned NCS.")
        if self.ncs is not None and data.get("service"):
            try:
                data["ncs_callsign"] = callsigns.check(
                    self.ncs, data["service"], data.get("ncs_callsign", ""),
                    on=data.get("start_date"),
                )  # fmt: skip
            except ValueError as exc:
                self.add_error("ncs_callsign", str(exc))
        elif not self.ncs:
            data["ncs_callsign"] = ""
        if data.get("recurrence") == NetSchedule.Recurrence.WEEKLY and data.get("start_date"):
            data["weekdays"] = sorted(set(data.get("weekdays") or [data["start_date"].weekday()]))
        elif data.get("recurrence") != NetSchedule.Recurrence.WEEKLY:
            data["weekdays"] = []
        if data.get("recurrence") != NetSchedule.Recurrence.MONTHLY_WEEKDAY:
            data["month_week"] = None
        if (data.get("remind_minutes") is None) != (data.get("remind_stream") is None):
            self.add_error("remind_stream", "Give both the minutes and where it goes, or neither.")
        return data

    def save(self, commit=True):
        schedule = super().save(commit=False)
        schedule.ncs = self.ncs
        schedule.weekdays = self.cleaned_data.get("weekdays") or []
        schedule.month_week = self.cleaned_data.get("month_week")
        if commit:
            schedule.save()
            self.save_m2m()
        return schedule
