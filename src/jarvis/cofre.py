"""Cofre de credenciais do Windows (Gerenciador de Credenciais) para as chaves do Jarvis.

As chaves secretas (Gemini, ElevenLabs e o token do Spotify) ficam no cofre da conta do
usuario do Windows, protegidas pelo proprio sistema (DPAPI), e nao em texto puro num arquivo.
Usa a API ``advapi32`` (CredReadW, CredWriteW, CredDeleteW) por ``ctypes``: nenhuma
dependencia nova.

Regras:
- cada chave vira uma credencial generica chamada ``Jarvis/<NOME>``, so da conta atual
  (``CRED_PERSIST_LOCAL_MACHINE``: nao sobe para outros computadores);
- fora do Windows, ou com ``JARVIS_SEM_COFRE=sim``, o cofre fica indisponivel e quem chama
  continua usando o ``.env`` do usuario;
- nenhum valor e escrito em log ou em mensagem de erro;
- nada aqui levanta excecao para quem chama: falha vira ``False``/``None`` + log.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any, Protocol

logger = logging.getLogger(__name__)

SERVICO = "Jarvis"
_VARIAVEL_DESLIGAR = "JARVIS_SEM_COFRE"
_SIM = frozenset({"sim", "s", "true", "1", "yes", "y"})

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


class Backend(Protocol):
    """O que o cofre precisa fazer (o Windows de verdade ou um falso nos testes)."""

    def ler(self, alvo: str) -> str | None: ...

    def gravar(self, alvo: str, valor: str) -> bool: ...

    def apagar(self, alvo: str) -> bool: ...


class _CofreWindows:
    """Backend real: Gerenciador de Credenciais do Windows."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENCIAL(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        advapi = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        advapi.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CREDENCIAL)),
        ]
        advapi.CredReadW.restype = wintypes.BOOL
        advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENCIAL), wintypes.DWORD]
        advapi.CredWriteW.restype = wintypes.BOOL
        advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        advapi.CredDeleteW.restype = wintypes.BOOL
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        advapi.CredFree.restype = None
        self._ct = ctypes
        self._advapi = advapi
        self._tipo = CREDENCIAL

    def ler(self, alvo: str) -> str | None:
        ct = self._ct
        ponteiro = ct.POINTER(self._tipo)()
        if not self._advapi.CredReadW(alvo, _CRED_TYPE_GENERIC, 0, ct.byref(ponteiro)):
            erro = ct.get_last_error()
            if erro != _ERROR_NOT_FOUND:
                logger.warning("cofre: CredReadW falhou (erro %s)", erro)
            return None
        try:
            cred = ponteiro.contents
            bruto = ct.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return bruto.decode("utf-16-le")
        finally:
            self._advapi.CredFree(ponteiro)

    def gravar(self, alvo: str, valor: str) -> bool:
        ct = self._ct
        dados = valor.encode("utf-16-le")
        buffer = (ct.c_ubyte * len(dados)).from_buffer_copy(dados)
        cred = self._tipo()
        cred.Type = _CRED_TYPE_GENERIC
        cred.TargetName = alvo
        cred.Comment = "Chave do Jarvis"
        cred.CredentialBlobSize = len(dados)
        cred.CredentialBlob = ct.cast(buffer, ct.POINTER(ct.c_ubyte))
        cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "Jarvis"
        if not self._advapi.CredWriteW(ct.byref(cred), 0):
            logger.warning("cofre: CredWriteW falhou (erro %s)", ct.get_last_error())
            return False
        return True

    def apagar(self, alvo: str) -> bool:
        if self._advapi.CredDeleteW(alvo, _CRED_TYPE_GENERIC, 0):
            return True
        erro = self._ct.get_last_error()
        if erro == _ERROR_NOT_FOUND:
            return True  # ja nao existia: o resultado e o mesmo
        logger.warning("cofre: CredDeleteW falhou (erro %s)", erro)
        return False


def _criar_backend_padrao() -> Backend | None:
    if sys.platform != "win32":
        return None
    try:
        return _CofreWindows()
    except Exception:  # noqa: BLE001 - sem cofre, o Jarvis segue com o .env
        logger.warning("cofre do Windows indisponivel", exc_info=True)
        return None


_backend: Any = _criar_backend_padrao()


def _alvo(nome: str) -> str:
    return f"{SERVICO}/{nome}"


def disponivel() -> bool:
    """True se o cofre do Windows pode ser usado (e a pessoa nao o desligou)."""
    if _backend is None:
        return False
    return os.environ.get(_VARIAVEL_DESLIGAR, "").strip().lower() not in _SIM


def ler(nome: str) -> str | None:
    """Valor guardado para ``nome``, ou None (nao existe, cofre indisponivel ou erro)."""
    if not disponivel():
        return None
    try:
        valor = _backend.ler(_alvo(nome))
    except Exception:  # noqa: BLE001 - nunca derruba o Jarvis
        logger.warning("cofre: nao consegui ler %s", nome, exc_info=True)
        return None
    return valor if isinstance(valor, str) and valor else None


def gravar(nome: str, valor: str) -> bool:
    """Guarda ``valor`` para ``nome``. True se o cofre aceitou."""
    if not disponivel() or not isinstance(valor, str) or not valor:
        return False
    try:
        return bool(_backend.gravar(_alvo(nome), valor))
    except Exception:  # noqa: BLE001
        logger.warning("cofre: nao consegui gravar %s", nome, exc_info=True)
        return False


def apagar(nome: str) -> bool:
    """Apaga ``nome`` do cofre. True tambem quando ele ja nao existia."""
    if not disponivel():
        return False
    try:
        return bool(_backend.apagar(_alvo(nome)))
    except Exception:  # noqa: BLE001
        logger.warning("cofre: nao consegui apagar %s", nome, exc_info=True)
        return False
