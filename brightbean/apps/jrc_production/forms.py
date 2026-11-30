from django import forms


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
