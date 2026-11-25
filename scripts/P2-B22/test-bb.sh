#!/bin/sh
# Same pytest flags as wt-test.sh, exclusively against this block's own PostgreSQL.
set -eu
[ "${JRC_PROJECT:-}" = jrc-p2b22 ] || exit 2
cd "$(dirname "$0")/../.."
mkdir -p ops/test-output/P2-B22
sh scripts/P2-B22/prepare-test-db.sh
run_batch() {
  batch=$1; shift
  if docker compose --project-name jrc-p2b22 --env-file .env exec -T -e PYTHONPATH=/jrc-scripts/P2-B22 -e JRC_BB_TEST_BATCH="$batch" jrc-bb-web \
    timeout --signal=TERM --kill-after=10s 600s pytest -p no:cacheprovider -o addopts="" \
    --reuse-db --create-db -q --tb=short --ds=batch_settings "$@" \
    > "ops/test-output/P2-B22/full-$batch.log" 2>&1; then
    tail -1 "ops/test-output/P2-B22/full-$batch.log"
  else
    tail -65 "ops/test-output/P2-B22/full-$batch.log"
    return 1
  fi
}
run_selected() {
  case "$1" in
    1) run_batch "$1" apps/accounts apps/analytics apps/api apps/api_keys apps/approvals ;;
    2) run_batch "$1" apps/calendar apps/client_portal apps/common ;;
    3) run_batch "$1" apps/composer ;;
    4) run_batch "$1" apps/credentials apps/inbox apps/intelligence ;;
    51) run_batch "$1" apps/jrc_channels apps/jrc_storage ;;
    52) run_batch "$1" apps/jrc_texts apps/jrc_thumbnails ;;
    7) run_batch "$1" apps/jrc_ui apps/jrc_video ;;
    8) run_batch "$1" apps/mcp apps/media_library apps/members apps/notifications ;;
    9) run_batch "$1" apps/oauth_server apps/onboarding apps/organizations apps/publisher apps/settings_manager apps/social_accounts apps/workspaces ;;
    10) run_batch "$1" tests ;;
    61) run_batch "$1" apps/jrc_production/tests/test_board_actions_trash_search.py apps/jrc_production/tests/test_captions.py apps/jrc_production/tests/test_channel_removal.py apps/jrc_production/tests/test_detail_feedback.py apps/jrc_production/tests/test_planning_rights.py apps/jrc_production/tests/test_production.py apps/jrc_production/tests/test_rename_deletion_rejections.py ;;
    62) run_batch "$1" apps/jrc_production/tests/test_approval_modes.py apps/jrc_production/tests/test_composer_captions.py apps/jrc_production/tests/test_edit_planned_and_delete.py apps/jrc_production/tests/test_import_edit_drag.py apps/jrc_production/tests/test_publish.py apps/jrc_production/tests/test_review_fixes.py apps/jrc_production/tests/test_shotlist.py apps/jrc_production/tests/test_text_history.py ;;
    63) run_batch "$1" apps/jrc_production/tests/test_channel_less.py apps/jrc_production/tests/test_content_detail.py apps/jrc_production/tests/test_detail_autosave.py apps/jrc_production/tests/test_history_migration.py apps/jrc_production/tests/test_outputs.py apps/jrc_production/tests/test_publisher_race.py apps/jrc_production/tests/test_review_import_unschedule.py apps/jrc_production/tests/test_text_escaping.py apps/jrc_production/tests/test_workspace_scope.py ;;
    64) run_batch "$1" apps/jrc_production/tests/test_approval.py apps/jrc_production/tests/test_board.py apps/jrc_production/tests/test_board_overview.py apps/jrc_production/tests/test_content_creation.py apps/jrc_production/tests/test_notifications.py apps/jrc_production/tests/test_role_permissions.py apps/jrc_production/tests/test_version_comments.py ;;
    *) echo "Unknown batch" >&2; return 2 ;;
  esac
}
[ "$#" -gt 0 ] || set -- 1 2 3 4 51 52 61 62 63 64 7 8 9 10
failed=0
for batch in "$@"; do
  run_selected "$batch" || failed=1
done
exit "$failed"
