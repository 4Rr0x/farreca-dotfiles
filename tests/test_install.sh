#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tmp_home="$(mktemp -d)"
trap 'rm -rf "$tmp_home"' EXIT

fail() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

assert_symlink_to() {
  local path="$1"
  local target="$2"

  [ -L "$path" ] || fail "$path is not a symlink"
  [ "$(readlink "$path")" = "$target" ] || fail "$path does not point to $target"
}

mkdir -p "$tmp_home/.config"
printf 'old git config\n' > "$tmp_home/.gitconfig"

HOME="$tmp_home" "$repo_root/install.sh"

assert_symlink_to "$tmp_home/.gitconfig" "$repo_root/.gitconfig"
assert_symlink_to "$tmp_home/.zshrc" "$repo_root/.zshrc"
assert_symlink_to "$tmp_home/.tmux.conf.local" "$repo_root/.tmux.conf.local"
assert_symlink_to "$tmp_home/.config/nvim" "$repo_root/nvim"

backup_file="$(find "$tmp_home/.dotfiles-backup" -path '*/.gitconfig' -type f | head -n 1)"
[ -n "$backup_file" ] || fail "existing .gitconfig was not backed up"
[ "$(cat "$backup_file")" = "old git config" ] || fail "backup did not preserve .gitconfig contents"

HOME="$tmp_home" "$repo_root/install.sh"

printf 'PASS: install.sh links dotfiles and backs up existing files\n'

copy_home="$(mktemp -d)"
trap 'rm -rf "$tmp_home" "$copy_home"' EXIT

HOME="$copy_home" "$repo_root/install.sh"
HOME="$copy_home" "$repo_root/install.sh" --copy

[ -f "$copy_home/.gitconfig" ] || fail "--copy did not create .gitconfig"
[ ! -L "$copy_home/.gitconfig" ] || fail "--copy left .gitconfig as a symlink"
[ -d "$copy_home/.config/nvim" ] || fail "--copy did not create nvim directory"
[ ! -L "$copy_home/.config/nvim" ] || fail "--copy left nvim as a symlink"

printf 'PASS: install.sh --copy replaces links with real files\n'
