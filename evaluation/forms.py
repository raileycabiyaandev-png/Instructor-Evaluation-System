import re

from django import forms

from .models import EvaluationPeriod


class EvaluationPeriodForm(forms.ModelForm):

    class Meta:
        model = EvaluationPeriod

        fields = [
            'school_year',
            'semester',
            'term',
            'start_date',
            'end_date',
            'is_active',
        ]

        widgets = {
            # Numbers and one dash only. The browser blocks letters while typing,
            # and clean_school_year() below checks again on the server.
            'school_year': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. 2026-2027',
                'autocomplete': 'off',
                'inputmode': 'numeric',
                'maxlength': '9',
                'pattern': r'\d{4}-\d{4}',
                'title': 'Use numbers only, like 2026-2027',
                'oninput': "this.value = this.value.replace(/[^0-9-]/g, '')",
            }),

            'semester': forms.Select(attrs={'class': 'form-control'}),
            'term': forms.Select(attrs={'class': 'form-control'}),

            'start_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
            }),

            'end_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'form-control',
            }),

            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }

    def clean_school_year(self):
        value = (self.cleaned_data.get('school_year') or '').strip()

        # Must look like 2026-2027 (4 digits, a dash, 4 digits)
        if not re.fullmatch(r'\d{4}-\d{4}', value):
            raise forms.ValidationError(
                "Use numbers only, in this format: 2026-2027."
            )

        first, second = (int(part) for part in value.split('-'))

        if not 2000 <= first <= 2100:
            raise forms.ValidationError("Please enter a valid school year.")

        if second != first + 1:
            raise forms.ValidationError(
                "The second year must be 1 year after the first (example: 2026-2027)."
            )

        return value

    def clean(self):
        cleaned_data = super().clean()

        start = cleaned_data.get("start_date")
        end = cleaned_data.get("end_date")

        if start and end and start > end:
            raise forms.ValidationError("End date must be after start date.")

        return cleaned_data