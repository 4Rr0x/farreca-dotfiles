#!/usr/bin/env sh
set -eu

mode="link"

usage() {
  cat <<'EOF'
Usage: ./install.sh [--copy] [-h|--help]

Apply these dotfiles to $HOME.

By default the script creates symlinks:
  ~/.gitconfig        -> repo/.gitconfig
  ~/.zshrc            -> repo/.zshrc
  ~/.tmux.conf.local  -> repo/.tmux.conf.local
  ~/.config/nvim      -> repo/nvim

Use --copy to copy files instead of linking them.
Existing files are moved to ~/.dotfiles-backup/<timestamp>/ first.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --copy)
      mode="copy"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n\n' "$1" >&2
      usage >&2
      exit 1
      ;;
  esac
  shift
done

repo_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
backup_dir="$HOME/.dotfiles-backup/$(date +%Y%m%d-%H%M%S)"

backup_path() {
  src="$1"
  dest="$2"

  if [ "$mode" = "link" ] && [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
    return 0
  fi

  if [ -e "$dest" ] || [ -L "$dest" ]; then
    backup_dest="$backup_dir/${dest#$HOME/}"
    mkdir -p "$(dirname "$backup_dest")"
    mv "$dest" "$backup_dest"
    printf 'Backed up %s -> %s\n' "$dest" "$backup_dest"
  fi
}

install_one() {
  src="$1"
  dest="$2"

  mkdir -p "$(dirname "$dest")"
  backup_path "$src" "$dest"

  if [ "$mode" = "copy" ]; then
    if [ -d "$src" ]; then
      cp -R "$src" "$dest"
    else
      cp "$src" "$dest"
    fi
    printf 'Copied %s -> %s\n' "$src" "$dest"
  else
    if [ -L "$dest" ] && [ "$(readlink "$dest")" = "$src" ]; then
      printf 'Already linked %s -> %s\n' "$dest" "$src"
    else
      ln -s "$src" "$dest"
      printf 'Linked %s -> %s\n' "$dest" "$src"
    fi
  fi
}

install_one "$repo_dir/.gitconfig" "$HOME/.gitconfig"
install_one "$repo_dir/.zshrc" "$HOME/.zshrc"
install_one "$repo_dir/.tmux.conf.local" "$HOME/.tmux.conf.local"
install_one "$repo_dir/nvim" "$HOME/.config/nvim"

printf '\nDone. Restart your shell, tmux, or Neovim to pick up changes.\n'
