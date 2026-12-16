# Read by bash (BASH_ENV) before each shell command of an interactive opencode session.
# opencode does not check a variable assignment or `export`, so without this file
# `export PATH=bin:/usr/bin; ls` would run a file the session wrote, and
# `CDPATH=/x; cd y` would leave the study root. Every variable below is frozen at its
# current value: an assignment to it fails, and a bare one ends the command line.
# Left out on purpose: PWD and OLDPWD (frozen, every `cd` fails; opencode asks for
# `cd -`). The proxy and OpenSSL names cover board_wait.py, the one allowed command that goes
# online: it reads only these proxy names. Kept in step with session_policy.opencode_shell_env().
unset CDPATH GLOBIGNORE EXECIGNORE
export -n BASH_ENV ENV
readonly PATH CDPATH GLOBIGNORE EXECIGNORE HOME BASH_ENV ENV BASH_CMDS BASH_ALIASES \
  LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT LD_DEBUG_OUTPUT LD_PROFILE_OUTPUT GCONV_PATH \
  PYTHONPATH PYTHONHOME PYTHONUSERBASE PYTHONSTARTUP PYTHONPLATLIBDIR \
  PYTHONPYCACHEPREFIX PYTHONWARNINGS PYTHONBREAKPOINT \
  OPENSSL_CONF OPENSSL_MODULES OPENSSL_ENGINES SSL_CERT_FILE SSL_CERT_DIR \
  https_proxy HTTPS_PROXY all_proxy ALL_PROXY
