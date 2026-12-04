#!/bin/bash --login
# One AortaCFD-app run on a csf3 multicore node: the pipeline steps of the gallery batch,
# then the web export. Submit from the app folder on csf3 scratch, for example
#
#   sbatch -p multicore_small -n 16 -t 1-00:00:00 -J g3x_span26 scripts/gallery/csf3/job_pipeline.slurm \
#       G3ext mesh_fine_span26 cases_input/G3ext/config_mesh_fine_span26.json
#
# multicore_small takes up to 40 cores on one node and usually starts sooner than multicore.
#
# Optional 4th argument: an end time in seconds for a short test run (no export).
# The core count in the config (nProcessors, subdomains) must equal -n.
# A watchdog stops the run when the solver time step collapses (deltaT under 1e-8 s) or the
# solver time does not advance for 30 minutes, so a dead run does not hold the node to its limit.
# It also stops a run that makes fewer than 300 solver steps in its first hour: on a healthy node the
# G3ext meshes make thousands (mid: about 270 a minute on 8 cores), while a slow shared node made
# about 10 an hour (fine, node4078, 30 Nov 2026) and used up the whole time limit.
# The watchdog ends once the solver log prints End: reconstruction of the fine and finest meshes takes
# longer than 30 minutes, and the stuck-time check stopped both after the solver had finished (1-2 Dec 2026).
#
# To finish a run whose solver is done, set STEPS in the submitting shell, for example
#   STEPS=reconstruct,hemodynamics sbatch ... scripts/gallery/csf3/job_pipeline.slurm G3ext RUN CFG
# (sbatch passes the shell environment by default.) Do not put STEPS in --export=ALL,STEPS=a,b: sbatch splits
# that list at every comma, so STEPS arrives as "a" only (the 3 Dec finish jobs ran reconstruct and skipped
# hemodynamics this way). The run folder is reused (same run name); the case step, which clears the folder, is left out.
#SBATCH -p multicore
#SBATCH -o slurm/%x_%j.log

CASE=$1; RUN=$2; CFG=$3; END=$4
APPDIR=${SLURM_SUBMIT_DIR:-$PWD}
cd "$APPDIR" || exit 1
module purge
module load apps/gcc/openfoam/12
source /opt/apps/apps/gcc/openfoam/12/OpenFOAM-12/etc/bashrc
# No anaconda module: it puts an older libstdc++ ahead of OpenFOAM's (blockMesh: GLIBCXX_3.4.32 not found).
# The venv was made from the anaconda Python and runs without the module.
export PYTHONNOUSERSITE=1 OMP_NUM_THREADS=1
source "$APPDIR/../venv/bin/activate"
# Windkessel library built from OpenFOAM-WK into its own folder (not the older one in ~/OpenFOAM)
export FOAM_USER_LIBBIN=$APPDIR/../lib
export LD_LIBRARY_PATH=$FOAM_USER_LIBBIN:$LD_LIBRARY_PATH

STEPS=${STEPS:-case,mesh,boundary,solver,reconstruct,hemodynamics}
EXTRA=()
if [ -n "$END" ]; then STEPS=case,mesh,boundary,solver; EXTRA=(--end-time "$END"); RUN=${RUN}_test; fi
echo "node $(hostname) cores ${SLURM_NTASKS} start $(date) run $CASE/$RUN config $CFG"
echo "cpus allowed $(taskset -cp $$ 2>/dev/null | awk -F': ' '{print $2}') load $(cut -d' ' -f1-3 /proc/loadavg)"

SOLVERLOG=$APPDIR/output/$CASE/$RUN/openfoam/logs/log.solver
watchdog() {
    local last="" same=0 polls=0
    while sleep 120; do
        [ -f "$SOLVERLOG" ] || continue
        grep -qx 'End' "$SOLVERLOG" && { echo "solver finished, watchdog off $(date)"; return; }
        polls=$((polls + 1))
        local dt t
        if [ "$polls" -eq 30 ]; then
            local steps
            steps=$(grep -c '^Time =' "$SOLVERLOG")
            echo "solver steps in first hour: $steps"
            if [ "$steps" -lt 300 ]; then
                echo "WATCHDOG: only $steps steps in the first hour (slow node), stopping $(date)"; kill -TERM -- "-$PY"; return
            fi
        fi
        dt=$(grep -E '^deltaT' "$SOLVERLOG" | tail -1 | awk '{print $3}')
        t=$(grep -E '^Time =' "$SOLVERLOG" | tail -1 | awk '{print $3}')
        if [ -n "$dt" ] && awk -v d="$dt" 'BEGIN{exit !(d < 1e-8)}'; then
            echo "WATCHDOG: deltaT $dt at Time $t, stopping $(date)"; kill -TERM -- "-$PY"; return
        fi
        if [ -n "$t" ] && [ "$t" = "$last" ]; then same=$((same + 1)); else same=0; last=$t; fi
        if [ "$same" -ge 15 ]; then
            echo "WATCHDOG: Time stuck at $t for 30 min, stopping $(date)"; kill -TERM -- "-$PY"; return
        fi
    done
}
# The pipeline runs in its own process group so the watchdog stops only this run's processes.
setsid python run_patient.py "$CASE" --config "$CFG" --steps "$STEPS" --run-name "$RUN" "${EXTRA[@]}" < /dev/null &
PY=$!
watchdog &
WD=$!
wait "$PY"
rc=$?
kill "$WD" 2>/dev/null
echo "pipeline exit $rc $(date)"
grep -m1 -E 'cells:' "output/$CASE/$RUN/openfoam/logs/log.checkMesh" 2>/dev/null
grep -E '^ExecutionTime' "$SOLVERLOG" 2>/dev/null | tail -1
grep -hE 'CHECK|FAIL|RISK|WARN' "output/$CASE/$RUN/reports/"*.txt 2>/dev/null | sort -u | head -20 | sed 's/^/flag: /'
if [ $rc -eq 0 ] && [ -z "$END" ]; then
    python -m aortacfd_lib.web_export "output/$CASE/$RUN" -o "output/_bundles/${CASE}__${RUN}" < /dev/null \
        && echo "exported" || echo "EXPORT FAILED"
fi
echo "end $(date) exit $rc"
exit $rc
