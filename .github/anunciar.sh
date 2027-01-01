#!/usr/bin/env bash
# Põe no config.yaml a versão cuja imagem já está publicada: é ela que o HA mostra como atualização.
set -euo pipefail
nova=$1
config=ha-app/reconhecimento_facial/config.yaml
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
for tentativa in 1 2 3; do  # a main pode ter recebido outro commit enquanto isso
  git fetch -q origin main
  git reset -q --hard origin/main
  atual=$(sed -n 's/^version: "\(.*\)"$/\1/p' "$config")
  test -n "$atual"
  if [ "$(printf '%s\n' "$atual" "$nova" | sort -V | tail -1)" = "$atual" ]; then  # igual, ou uma execução antiga repetida
    echo "O HA já mostra a $atual"
    exit 0
  fi
  sed -i "s/^version: \".*\"$/version: \"$nova\"/" "$config"
  git commit -q -m "Versao $nova disponivel para instalar" -- "$config"
  if git push -q origin HEAD:main; then
    echo "Versão mostrada no HA: $atual -> $nova"
    exit 0
  fi
  sleep 5
done
exit 1
