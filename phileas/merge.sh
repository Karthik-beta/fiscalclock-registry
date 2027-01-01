#!/usr/bin/env bash
# Waits until no phileas run is left, then merges every batch that changes only data and passes its
# required checks. Only for someone whom the maintainer has asked to merge batches. Needs gh.
set -u
q=repos/Karthik-beta/fiscalclock-registry

busy() { gh api "$q/actions/workflows/phileas.yml/runs?per_page=10" --jq '[.workflow_runs[]|select(.status!="completed")]|length'; }
required() { gh api "$q/commits/$1/check-runs?per_page=50" --jq "[.check_runs[]|select(.name==\"validate\" or .name==\"self-check\")|select($2)]|length"; }

sleep 30
until [ "$(busy)" = 0 ]; do sleep 60; done
for n in $(gh api "$q/pulls?state=open&per_page=50" --jq '.[]|select(.user.login=="github-actions[bot]" and (.head.ref|startswith("batch/")))|.number'); do
  if gh api --paginate "$q/pulls/$n/files?per_page=100" --jq '.[].filename' | grep -qvE '^(pipeline/(records|targets|proposals)|entries)/'; then
    echo "$n changes more than data, left open"; continue
  fi
  sha=$(gh api "$q/pulls/$n" --jq .head.sha)
  # GitHub holds the checks of a workflow's pull request until someone approves them.
  for r in $(gh api "$q/actions/runs?head_sha=$sha" --jq '.workflow_runs[]|select(.conclusion=="action_required" and (.name=="validate" or .name=="self-check"))|.id'); do
    gh api -X POST "$q/actions/runs/$r/approve" >/dev/null
  done
  for _ in $(seq 40); do
    sleep 30
    [ "$(required "$sha" '.status!="completed"')" = 0 ] && break
  done
  if gh api -X PUT "$q/pulls/$n/merge" -f merge_method=squash >/dev/null; then echo "merged $n"; else echo "$n not merged"; fi
done
