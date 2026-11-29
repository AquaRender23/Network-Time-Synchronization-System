#!/usr/bin/env bash
# Usage: scripts/run_tests.sh unit | experiments [scenario numbers] | analyze | all
#   unit         unit + UDP integration tests (no root, no Mininet needed)
#   experiments  the Mininet scenarios (needs the controller running in another terminal; uses sudo)
#   analyze      CSV summaries + graphs from results/
cd "$(dirname "$0")/.."
[ -d .venv ] && source .venv/bin/activate
case "${1:-all}" in
  unit)        python3 -m unittest discover -s tests -v ;;
  experiments) shift; sudo /usr/bin/env python3 topology/run_experiments.py ${@:+--only "$@"} ;;
  analyze)     python3 src/analyze_results.py ;;
  all)         python3 -m unittest discover -s tests && sudo /usr/bin/env python3 topology/run_experiments.py && python3 src/analyze_results.py ;;
  *) echo "usage: $0 unit|experiments [n...]|analyze|all"; exit 2 ;;
esac
