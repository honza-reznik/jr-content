from django import forms
from django.utils import timezone


class ProposedDateForm(forms.Form):
    proposed_publish_at = forms.DateTimeField(required=False, input_formats=["%Y-%m-%dT%H:%M"])


class PublicationDateForm(forms.Form):
    scheduled_at = forms.DateTimeField(
        label="Publication date and time",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local", "class": "rounded-lg border border-stone-300 px-3 py-2 w-full"},
        ),
    )

    def __init__(self, *args, require_future=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.require_future = require_future

    def clean_scheduled_at(self):
        value = self.cleaned_data["scheduled_at"]
        if self.require_future and value <= timezone.now():
            raise forms.ValidationError("Choose a future publication date and time.")
        return value
