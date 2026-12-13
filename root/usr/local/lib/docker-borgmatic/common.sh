# Shared helpers for the init scripts and borgmatic-start. Source it:
#   . /usr/local/lib/docker-borgmatic/common.sh

# is_true VALUE: success for true, 1, yes or on (any case). Every boolean
# option in this image is parsed with this function.
is_true() {
  case "${1,,}" in
    true | 1 | yes | on) return 0 ;;
  esac
  return 1
}

# init_error PREFIX MESSAGE: log an error. With STRICT_INIT true the container
# is halted with a non-zero exit code instead of carrying on.
init_error() {
  echo "${1} ERROR: ${2}"
  if is_true "${STRICT_INIT}"; then
    echo "${1} STRICT_INIT is on: stopping the container."
    echo 1 > /run/s6-linux-init-container-results/exitcode
    /run/s6/basedir/bin/halt
    exit 1
  fi
  return 0
}
