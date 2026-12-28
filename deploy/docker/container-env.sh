# deploy/docker/container-env.sh — where a container keeps what is the owner's (H625).
#
# Read by entrypoint.sh (the hub and the coordinator) and nerva.sh (the command), so that both
# look in the same places. A container is replaced on every update and only its volume stays:
#
#   * HOME becomes the data root. Docker gives every process root's home folder, which the
#     unprivileged user cannot write and which goes with the container: the key that opens the
#     backups would be lost, or never made. A HOME of your own is left alone;
#   * so does the data home (NERVA_USER_HOME), where added skills and your own texts for the
#     agents are kept. Without it they belong into the program folder, which is the image's.
data_root="${NERVA_HOME:-${JARVIS_HOME:-/data}}"

case "${HOME:-}" in
    ''|/|/root) HOME="$data_root"; export HOME ;;
esac

# One variable with two spellings: fill the one that is there, never set both.
if [ -z "${NERVA_USER_HOME:-}${JARVIS_USER_HOME:-}" ]; then
    if [ -n "${NERVA_USER_HOME+set}" ]; then
        NERVA_USER_HOME="$data_root"; export NERVA_USER_HOME
        unset JARVIS_USER_HOME
    else
        JARVIS_USER_HOME="$data_root"; export JARVIS_USER_HOME
    fi
fi
