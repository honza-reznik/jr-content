from apps.common.managers import WorkspaceScopedManager


def with_content_item_counts(queryset):
    """Load active carousel sizes with the outputs instead of querying once per card."""
    from django.db.models import Count, Q

    return queryset.annotate(
        _content_item_count=Count("content_items", filter=Q(content_items__trashed_at__isnull=True), distinct=True)
    )


class ActivePostManager(WorkspaceScopedManager):
    def get_queryset(self):
        return super().get_queryset().filter(trashed_at__isnull=True)


class ActivePlatformPostManager(WorkspaceScopedManager):
    """Copies of content that is not in the trash.

    The filter is a subquery, not a join. A join would make
    ``select_for_update()`` without ``of=`` lock the parent ``Post`` row too,
    in copy -> content order, the opposite of the publisher and ``move_content``.
    """

    def get_queryset(self):
        from apps.composer.models import Post

        return (
            super()
            .get_queryset()
            .filter(
                trashed_at__isnull=True,
                post_id__in=Post.all_objects.filter(trashed_at__isnull=True).values("pk"),
            )
        )
