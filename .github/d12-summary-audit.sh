capture_summary() {
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" && -s "$GITHUB_STEP_SUMMARY" ]] \
    && grep -Fxq '## promptcanon 评测报告' "$GITHUB_STEP_SUMMARY"; then
    cp "$GITHUB_STEP_SUMMARY" "$RUNNER_TEMP/d12-fixtures/action-summary.md"
  fi
}

trap capture_summary EXIT
