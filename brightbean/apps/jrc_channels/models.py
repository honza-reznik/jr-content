from django.db import models

from apps.common.validators import validate_hex_color

from .icons import icon_path


class ChannelProfile(models.Model):
    class Kind(models.TextChoices):
        MANUAL = "manual", "Manual"
        CUSTOM = "custom", "Custom"

    social_account = models.OneToOneField(
        "social_accounts.SocialAccount",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="jrc_channel",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.MANUAL)
    display_name = models.CharField(max_length=100, blank=True, default="")
    is_enabled = models.BooleanField(default=True)
    profile_url = models.URLField(max_length=2000, blank=True, default="")
    icon = models.ImageField(upload_to=icon_path, blank=True)
    favicon = models.ImageField(upload_to=icon_path, blank=True)
    color = models.CharField(max_length=7, blank=True, default="", validators=[validate_hex_color])
    output_formats = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.display_name or self.social_account.get_platform_display()

    def save(self, *args, **kwargs):
        if self._state.adding and not self.output_formats:
            from apps.composer.output_formats import initial_channel_formats

            self.output_formats = initial_channel_formats(self.social_account.platform)
        return super().save(*args, **kwargs)

    @property
    def effective_icon(self):
        return self.icon or self.favicon
