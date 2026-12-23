# Under the projects root, `claude` never stops at "Trust this folder?": tn records the answer
# for the repository first. Anywhere else claude asks as usual. `command claude` skips this;
# `[claude] trust = false` in ~/.config/tn/config.toml turns it off. Why: README.md, Trust.
if command -v tn >/dev/null; then
  claude() {
    if [[ -n $MYPROJECTS_DIR && $PWD/ == $MYPROJECTS_DIR/?* ]]; then
      command tn claude trust --quiet
    fi
    command claude "$@"
  }
fi
