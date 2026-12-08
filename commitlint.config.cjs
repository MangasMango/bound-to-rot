// Conventional Commits for Bound To Rot (issue #80).
// Default ruleset: @commitlint/config-conventional - a superset of the
// type list the old shell regex enforced (it adds revert/style on top of
// fix/feat/chore/docs/refactor/test/perf/ci/build).
// Merge commits are exempt: on pull_request events GitHub validates an
// ephemeral merge ref whose subject is auto-generated ("Merge <sha> into
// <sha>") and can never satisfy a type rule. Same exemption the removed
// shell script carried.
module.exports = {
  extends: ['@commitlint/config-conventional'],
  ignores: [(message) => /^merge /i.test(message)],
};
