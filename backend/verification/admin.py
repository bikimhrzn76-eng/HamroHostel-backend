from django.contrib import admin

from .models import Review

admin.site.register(Review, list_display=("organization", "rating", "comment", "created_at"))  # to remove abusive reviews
