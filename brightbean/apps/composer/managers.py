from django.db.models import Q

from apps.common.managers import WorkspaceScopedManager


def pending_content(*, prefix=""):
    """Match unpublished New content drafts across queries that join to their parent Post."""
    return Q(**{f"{prefix}jrc_production__pending_creation": True})


def visible_content(user, *, prefix=""):
    """The normal visibility rule for draft-aware browser and media lookups."""
    return ~pending_content(prefix=prefix) | Q(**{f"{prefix}author_id": user.pk})


def is_pending_content(post):
    production = getattr(post, "jrc_production", None)
    return production is not None and production.pending_creation


def with_output_siblings(queryset):
    """Load the labels' sibling data, for active outputs, with each row."""
    from django.contrib.postgres.expressions import ArraySubquery
    from django.db.models import OuterRef
    from django.db.models.functions import Coalesce, JSONObject

    from apps.composer.models import PlatformPost

    siblings = PlatformPost.all_objects.filter(
        post_id=OuterRef("post_id"), social_account_id=OuterRef("social_account_id"), trashed_at__isnull=True
    ).order_by()
    return queryset.annotate(
        _output_siblings=ArraySubquery(
            siblings.values(
                row=JSONObject(
                    id="pk",
                    name="output_name",
                    format="output_format",
                    number=Coalesce("display_number", "output_number"),
                )
            )
        )
    )


def prefetch_labeled_outputs():
    from django.db.models import Prefetch

    from apps.composer.models import PlatformPost

    return Prefetch(
        "platform_posts",
        queryset=with_output_siblings(
            PlatformPost.objects.select_related("social_account__jrc_channel", "jrc_publication")
        ),
    )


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
