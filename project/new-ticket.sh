#!/bin/bash
set -eu
slug=${1:?ticket slug}
[[ $slug =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]]
base=$(git rev-parse --verify origin/main)
last=$(git ls-tree --name-only "$base:project" | grep -E '^ticket-[0-9]+$' | sort -V | tail -1)
printf -v id '%03d' "$((10#${last#ticket-}+1))"
dir=".worktrees/ticket-$id--$slug"
git worktree add --no-track -b "ticket/$id-$slug" "$dir" "$base"
mkdir "$dir/project/ticket-$id"
