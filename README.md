# farreca dotfiles

Personal terminal and editor configuration for a Linux-style development setup.
The repo keeps shell, tmux, Git, and Neovim settings together so a new machine can
be brought close to the same workflow quickly.

## What's Inside

| Path | Purpose |
| --- | --- |
| `.gitconfig` | Global Git identity settings. |
| `.zshrc` | Zsh startup file with `fzf` integration and aliases for the Francinette/Paco Docker workflow. |
| `.tmux.conf.local` | Local overrides for [Oh my tmux!](https://github.com/gpakosz/.tmux), including mouse support, Vi keys, status bar theme, and tmux plugins. |
| `nvim/` | Neovim configuration written in Lua, managed with `lazy.nvim`. |

## Neovim Highlights

The Neovim config starts from `nvim/init.lua` and loads modules under
`nvim/lua/farreca/`.

- Core settings live in `nvim/lua/farreca/core/`.
- Plugins are grouped under `nvim/lua/farreca/plugins/`.
- `lazy.nvim` is bootstrapped automatically on first launch.
- Plugin versions are pinned in `nvim/lazy-lock.json`.
- Lua formatting preferences live in `nvim/stylua.toml`.

The setup includes LSP, completion, Telescope, Treesitter, Git tooling, UI
enhancements, Markdown preview, tmux navigation, and Codeium support.

## Requirements

Install the tools you want before linking these files:

- `zsh`
- `fzf`
- `tmux`
- Neovim 0.9+
- `git`
- `node` and `npm`, for some Neovim plugins/providers
- `python3`, for the Neovim Python provider
- Docker, if using the Francinette/Paco aliases in `.zshrc`

Optional but useful:

- A Nerd Font, such as Fira Code Nerd Font
- `lazygit`
- `ripgrep`
- `fd`
- `stylua`

## Installation

Run the installer from the repo root:

```sh
./install.sh
```

By default it creates symlinks into your home directory and moves existing files
to `~/.dotfiles-backup/<timestamp>/` before replacing them.

To copy files instead of linking them:

```sh
./install.sh --copy
```

You can also apply files manually. Back up existing config files first, then copy
or symlink the files you want.

Example using symlinks:

```sh
ln -s "$PWD/.gitconfig" "$HOME/.gitconfig"
ln -s "$PWD/.zshrc" "$HOME/.zshrc"
ln -s "$PWD/.tmux.conf.local" "$HOME/.tmux.conf.local"
ln -s "$PWD/nvim" "$HOME/.config/nvim"
```

If you use Oh my tmux!, keep its main `.tmux.conf` installed in your home
directory and use this repo's `.tmux.conf.local` as the local customization file.

## Notes

- `.zshrc` assumes the Francinette image is stored under
  `/home/arrox/francinette-image/`.
- The Francinette/Paco setup starts or loads Docker resources during shell
  startup, so adjust those paths before using it on another machine.
- The Neovim config sets 42 header globals in
  `nvim/lua/farreca/core/global.lua`.
- Some commands and mappings expect external tools such as `lazygit`, `make`,
  `bear`, `curl`, and shell scripts outside this repo.

## Updating

After editing Neovim plugins, open Neovim and run:

```vim
:Lazy sync
```

After editing tmux settings, reload tmux:

```sh
tmux source-file ~/.tmux.conf
```

Keep `nvim/lazy-lock.json` committed when plugin versions change intentionally.
