#!/bin/sh
# Asks the sidecar for the reward. It is ready once Harbor's collect hook
# has ended the run and its score has arrived; until then this waits. On a
# failure nothing is written, so the trial ends in an error, not a 0.
set -eu

out=/logs/verifier
curl -fsS --max-time {{verifier_wait_s}} http://casuro:8080/reward.json -o "$out/reward.json.part"
curl -fsS --max-time 30 http://casuro:8080/casuro.json -o "$out/casuro.json" || true
mv "$out/reward.json.part" "$out/reward.json"
cat "$out/reward.json"
