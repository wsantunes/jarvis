"""Segredos do Jarvis (chaves de API): cofre do Windows e ``.env`` da pasta do usuario.

No Windows, as chaves secretas (Gemini, ElevenLabs, token do Spotify) ficam no Gerenciador de
Credenciais (``jarvis.cofre``); as chaves antigas do ``.env`` sao migradas na primeira abertura
(``migrar_segredos_para_cofre``). O que nao e segredo (ID da voz, modelo, Client ID do Spotify) e,
em outros sistemas ou se o cofre falhar, tambem as chaves, ficam no ``.env`` em
``%APPDATA%\\Jarvis\\.env`` (``~/.config/jarvis/.env`` nos outros sistemas), ao lado do
``preferencias.json``. A janela de configuracao grava SEMPRE aqui ou no cofre; o ``.env`` da
pasta do projeto (modo desenvolvedor) nunca e alterado.

Regras do ``.env``:
- escrita atomica (arquivo temporario na mesma pasta + ``os.replace``);
- linhas que nao sao das chaves alteradas (outras variaveis, comentarios, linhas em branco)
  ficam exatamente como estavam;
- valores so com caracteres seguros (sem quebra de linha, aspas, espaco, ``#`` ou ``$``), para
  ninguem conseguir injetar outra variavel pelo valor;
- nenhum valor e escrito em log ou devolvido em mensagem.
"""

from __future__ import annotations

import io
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

from jarvis import cofre

logger = logging.getLogger(__name__)

ARQUIVO = ".env"

GEMINI_API_KEY = "GEMINI_API_KEY"
ELEVENLABS_API_KEY = "ELEVENLABS_API_KEY"
ELEVENLABS_VOICE_ID = "ELEVENLABS_VOICE_ID"
ELEVENLABS_MODEL = "ELEVENLABS_MODEL"
# Spotify (opcional): o Client ID e publico; o refresh token e segredo (vem do login).
SPOTIFY_CLIENT_ID = "SPOTIFY_CLIENT_ID"
SPOTIFY_REFRESH_TOKEN = "SPOTIFY_REFRESH_TOKEN"  # noqa: S105 - nome da variavel, nao o valor
CHAVES_PERMITIDAS: frozenset[str] = frozenset(
    {
        GEMINI_API_KEY,
        ELEVENLABS_API_KEY,
        ELEVENLABS_VOICE_ID,
        ELEVENLABS_MODEL,
        SPOTIFY_CLIENT_ID,
        SPOTIFY_REFRESH_TOKEN,
    }
)

# Chaves secretas: no Windows ficam no cofre de credenciais (Gerenciador de Credenciais) e nao no
# .env. O ID da voz, o modelo e o Client ID do Spotify nao sao segredos e continuam no .env.
NOMES_NO_COFRE: frozenset[str] = frozenset(
    {GEMINI_API_KEY, ELEVENLABS_API_KEY, SPOTIFY_REFRESH_TOKEN}
)

_VALOR_SEGURO = re.compile(r"[A-Za-z0-9_.:\-]{1,256}")
_LINHA_VARIAVEL = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")

_CABECALHO = (
    "# Chaves do Jarvis salvas pela janela de configuracao.\n"
    "# Nao compartilhe este arquivo nem mostre na tela.\n"
)


def pasta_usuario() -> Path:
    """Pasta de dados do usuario (a mesma do ``preferencias.json``)."""
    from jarvis.ui import preferencias

    return preferencias.caminho_preferencias().parent


def caminho_env_usuario() -> Path:
    """Caminho do ``.env`` de segredos do usuario."""
    return pasta_usuario() / ARQUIVO


def valor_seguro(valor: object) -> bool:
    """True se ``valor`` pode ir para o .env sem aspas e sem risco de injetar linhas."""
    return isinstance(valor, str) and _VALOR_SEGURO.fullmatch(valor) is not None


def final_da_chave(chave: str) -> str:
    """Mostra so os 4 ultimos caracteres (``"…abcd"``); chave curta demais vira ``"…"``.

    Args:
        chave: a chave completa (nunca e devolvida).

    Returns:
        ``""`` sem chave; ``"…"`` + 4 ultimos caracteres para chaves de 12+ caracteres.
    """
    if not chave:
        return ""
    if len(chave) < 12:
        return "…"
    return "…" + chave[-4:]


def salvar_segredos(alteracoes: Mapping[str, str | None], caminho: Path | None = None) -> bool:
    """Grava (ou apaga, com valor None) chaves no .env do usuario, preservando o resto.

    Args:
        alteracoes: nome da variavel -> valor novo (None apaga a linha). So aceita nomes de
            ``CHAVES_PERMITIDAS`` e valores seguros (``valor_seguro``).
        caminho: arquivo a gravar; None usa ``caminho_env_usuario()``.

    Returns:
        True se gravou; False se algum nome/valor for invalido ou o disco falhar.
    """
    if not alteracoes:
        return True
    for nome, valor in alteracoes.items():
        if nome not in CHAVES_PERMITIDAS:
            logger.warning("variavel nao permitida no .env do usuario: %r", nome)
            return False
        if valor is not None and not valor_seguro(valor):
            logger.warning("valor recusado para %s (formato invalido)", nome)
            return False

    if caminho is not None or not cofre.disponivel():
        return _gravar_arquivo(alteracoes, caminho or caminho_env_usuario())

    # Cofre do Windows: as chaves secretas vao para ele e saem do .env; o resto fica no .env.
    # Se o cofre recusar uma chave, ela continua no .env (nunca se perde a chave).
    no_arquivo: dict[str, str | None] = {}
    no_cofre: list[str] = []
    for nome, valor in alteracoes.items():
        if nome not in NOMES_NO_COFRE:
            no_arquivo[nome] = valor
            continue
        guardou = cofre.apagar(nome) if valor is None else cofre.gravar(nome, valor)
        if guardou:
            no_cofre.append(nome)
            no_arquivo[nome] = None  # tira a linha antiga do .env, se houver
        else:
            logger.warning("cofre recusou %s; mantendo no .env do usuario", nome)
            no_arquivo[nome] = valor
    arquivo = caminho_env_usuario()
    if not arquivo.exists() and all(valor is None for valor in no_arquivo.values()):
        if no_cofre:
            logger.info("chaves atualizadas no cofre do Windows: %s", ", ".join(sorted(no_cofre)))
        return True  # nada a escrever no arquivo (nem criar um arquivo vazio)
    if not _gravar_arquivo(no_arquivo, arquivo):
        return False
    if no_cofre:
        logger.info("chaves atualizadas no cofre do Windows: %s", ", ".join(sorted(no_cofre)))
    return True


def _gravar_arquivo(alteracoes: Mapping[str, str | None], arquivo: Path) -> bool:
    """Grava ``alteracoes`` no ``.env`` ``arquivo`` (atomico); valores ja validados."""
    temporario: str | None = None
    try:
        linhas = _ler_linhas(arquivo)
        novas = _aplicar(linhas, alteracoes)
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        descritor, temporario = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=arquivo.parent)
        with os.fdopen(descritor, "w", encoding="utf-8", newline="\n") as saida:
            saida.write("".join(novas))
            saida.flush()
            os.fsync(saida.fileno())
        os.replace(temporario, arquivo)
        temporario = None
    except (OSError, UnicodeError, RuntimeError):
        logger.warning("nao consegui salvar as chaves em %s", sorted(alteracoes), exc_info=True)
        return False
    finally:
        if temporario is not None:
            try:
                os.unlink(temporario)
            except OSError:
                pass
    logger.info("chaves atualizadas no .env do usuario: %s", ", ".join(sorted(alteracoes)))
    return True


def ler_texto_env(arquivo: Path) -> str:
    """Le um .env editado a mao no Windows sem perder a chave por causa da codificacao.

    O Bloco de Notas e o PowerShell gravam UTF-8 com BOM, "Unicode" (UTF-16) ou ANSI
    (cp1252). Com BOM, a primeira variavel viraria ``\\ufeffGEMINI_API_KEY`` e a chave
    sumiria; em ANSI, um comentario com acento quebraria a leitura inteira.
    """
    dados = arquivo.read_bytes()
    if dados.startswith((b"\xff\xfe", b"\xfe\xff")):
        return dados.decode("utf-16")
    try:
        return dados.decode("utf-8-sig")
    except UnicodeDecodeError:
        return dados.decode("cp1252", errors="replace")


def ler_env_usuario(caminho: Path | None = None) -> dict[str, str]:
    """Variaveis do usuario: o ``.env`` dele mais as chaves do cofre do Windows.

    ``{}`` se nao houver nada ou nao der para ler. Usado para o que so a janela grava (como o
    acesso ao Spotify): nunca le o ``.env`` do projeto nem o ambiente. Com ``caminho`` explicito
    le so aquele arquivo (sem cofre). No uso normal, o valor do cofre vale mais que o do arquivo.
    """
    valores = _ler_arquivo_usuario(caminho or caminho_env_usuario())
    if caminho is None and cofre.disponivel():
        for nome in NOMES_NO_COFRE:
            guardado = cofre.ler(nome)
            if guardado:
                valores[nome] = guardado
    return valores


def _ler_arquivo_usuario(arquivo: Path) -> dict[str, str]:
    from dotenv import dotenv_values

    try:
        if not arquivo.exists():
            return {}
        valores = dotenv_values(stream=io.StringIO(ler_texto_env(arquivo)))
    except (OSError, UnicodeError, ValueError):
        logger.warning("nao consegui ler o .env do usuario", exc_info=True)
        return {}
    return {k: v for k, v in valores.items() if isinstance(k, str) and isinstance(v, str)}


def migrar_segredos_para_cofre() -> list[str]:
    """Passa as chaves secretas do ``.env`` do usuario para o cofre do Windows.

    Para cada chave: grava no cofre, le de volta para conferir e so entao tira a linha do
    ``.env``. Qualquer falha deixa a chave onde estava. O valor do ``.env`` (se existir)
    vale mais que o do cofre, pois e o que a pessoa acabou de colocar ali. Texto de exemplo
    (``cole_sua_chave_aqui``) nao e migrado.

    Returns:
        Nomes das chaves migradas (``[]`` sem cofre, sem chaves no ``.env`` ou em falha).
    """
    if not cofre.disponivel():
        return []
    from jarvis.config import _is_placeholder

    arquivo = caminho_env_usuario()
    valores = _ler_arquivo_usuario(arquivo)
    migradas: list[str] = []
    for nome in sorted(NOMES_NO_COFRE):
        valor = valores.get(nome, "").strip()
        if not valor or _is_placeholder(valor) or not valor_seguro(valor):
            continue
        if cofre.ler(nome) != valor and not cofre.gravar(nome, valor):
            continue
        if cofre.ler(nome) == valor:  # conferido: so agora o .env pode esquecer a chave
            migradas.append(nome)
    if migradas:
        if _gravar_arquivo({nome: None for nome in migradas}, arquivo):
            logger.info("chaves migradas para o cofre do Windows: %s", ", ".join(migradas))
        else:
            logger.warning("chaves no cofre, mas nao consegui limpar o .env; tente de novo")
    return migradas


def _ler_linhas(arquivo: Path) -> list[str]:
    if not arquivo.exists():
        return []
    texto = ler_texto_env(arquivo)
    linhas = texto.splitlines(keepends=True)
    if linhas and not linhas[-1].endswith(("\n", "\r")):
        linhas[-1] += "\n"
    return linhas


def _aplicar(linhas: list[str], alteracoes: Mapping[str, str | None]) -> list[str]:
    """Troca a primeira linha de cada variavel alterada, tira as repetidas e acrescenta as novas."""
    feitas: set[str] = set()
    resultado: list[str] = []
    for linha in linhas:
        achado = _LINHA_VARIAVEL.match(linha)
        nome = achado.group(1) if achado else None
        if nome is None or nome not in alteracoes:
            resultado.append(linha)
            continue
        if nome in feitas:
            continue  # linha repetida da mesma variavel: a primeira ja foi trocada
        feitas.add(nome)
        valor = alteracoes[nome]
        if valor is not None:
            resultado.append(f"{nome}={valor}\n")
    pendentes = [
        f"{nome}={valor}\n"
        for nome, valor in alteracoes.items()
        if nome not in feitas and valor is not None
    ]
    if pendentes:
        if not resultado:
            resultado.append(_CABECALHO)
        resultado.extend(pendentes)
    return resultado
