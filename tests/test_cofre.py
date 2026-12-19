"""Cofre de credenciais do Windows: as chaves secretas saem do .env e vao para o cofre.

Os testes usam um cofre falso em memoria; so o ultimo grupo usa o Gerenciador de Credenciais de
verdade (so no Windows), com um nome de servico exclusivo do teste, apagado no fim.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

from jarvis import armazenamento, cofre
from jarvis.config import Settings

GEMINI = "AIzaSyCOFRE_chave_de_teste_000000000000"
ELEVEN = "sk_cofre_teste_0123456789abcdef"
TOKEN = "refresh-token-de-teste-0123456789"


class CofreFalso:
    """Substitui o Gerenciador de Credenciais: guarda em um dicionario."""

    def __init__(self, recusar: set[str] | None = None) -> None:
        self.itens: dict[str, str] = {}
        self.recusar = recusar or set()

    def ler(self, alvo: str) -> str | None:
        return self.itens.get(alvo)

    def gravar(self, alvo: str, valor: str) -> bool:
        if alvo.split("/", 1)[1] in self.recusar:
            return False
        self.itens[alvo] = valor
        return True

    def apagar(self, alvo: str) -> bool:
        self.itens.pop(alvo, None)
        return True


@pytest.fixture
def falso(monkeypatch: pytest.MonkeyPatch) -> CofreFalso:
    backend = CofreFalso()
    monkeypatch.setattr(cofre, "_backend", backend)
    return backend


def _env() -> Path:
    return armazenamento.caminho_env_usuario()


# ---------------------------------------------------------------- disponibilidade
def test_sem_backend_o_cofre_fica_indisponivel() -> None:
    assert cofre.disponivel() is False
    assert cofre.ler("GEMINI_API_KEY") is None
    assert cofre.gravar("GEMINI_API_KEY", GEMINI) is False


def test_variavel_desliga_o_cofre(falso: CofreFalso, monkeypatch: pytest.MonkeyPatch) -> None:
    assert cofre.disponivel() is True
    monkeypatch.setenv("JARVIS_SEM_COFRE", "sim")
    assert cofre.disponivel() is False
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: GEMINI})
    assert falso.itens == {}  # foi para o .env
    assert GEMINI in _env().read_text(encoding="utf-8")


def test_erro_do_backend_nao_vaza_excecao(monkeypatch: pytest.MonkeyPatch) -> None:
    class Quebrado:
        def ler(self, alvo: str) -> str | None:
            raise OSError("boom")

        def gravar(self, alvo: str, valor: str) -> bool:
            raise OSError("boom")

        def apagar(self, alvo: str) -> bool:
            raise OSError("boom")

    monkeypatch.setattr(cofre, "_backend", Quebrado())
    assert cofre.ler("X") is None
    assert cofre.gravar("X", "abc") is False
    assert cofre.apagar("X") is False


# ---------------------------------------------------------------- salvar_segredos
def test_chaves_secretas_vao_para_o_cofre_e_nao_para_o_env(falso: CofreFalso) -> None:
    ok = armazenamento.salvar_segredos(
        {
            armazenamento.GEMINI_API_KEY: GEMINI,
            armazenamento.ELEVENLABS_API_KEY: ELEVEN,
            armazenamento.ELEVENLABS_VOICE_ID: "VozId123",
            armazenamento.SPOTIFY_CLIENT_ID: "a" * 32,
            armazenamento.SPOTIFY_REFRESH_TOKEN: TOKEN,
        }
    )
    assert ok
    assert falso.itens == {
        "Jarvis/GEMINI_API_KEY": GEMINI,
        "Jarvis/ELEVENLABS_API_KEY": ELEVEN,
        "Jarvis/SPOTIFY_REFRESH_TOKEN": TOKEN,
    }
    texto = _env().read_text(encoding="utf-8")
    assert "VozId123" in texto and "a" * 32 in texto  # nao sao segredos: ficam no .env
    for segredo in (GEMINI, ELEVEN, TOKEN):
        assert segredo not in texto


def test_so_segredos_nao_cria_env_vazio(falso: CofreFalso) -> None:
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: GEMINI})
    assert not _env().exists()


def test_apagar_chave_tira_do_cofre_e_do_env(falso: CofreFalso) -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"# nota\nGEMINI_API_KEY={GEMINI}\nOUTRA=1\n", encoding="utf-8")
    falso.itens["Jarvis/GEMINI_API_KEY"] = GEMINI
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: None})
    assert "Jarvis/GEMINI_API_KEY" not in falso.itens
    texto = _env().read_text(encoding="utf-8")
    assert GEMINI not in texto and "OUTRA=1" in texto and "# nota" in texto


def test_cofre_recusou_a_chave_fica_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = CofreFalso(recusar={"GEMINI_API_KEY"})
    monkeypatch.setattr(cofre, "_backend", backend)
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: GEMINI})
    assert backend.itens == {}
    assert f"GEMINI_API_KEY={GEMINI}" in _env().read_text(encoding="utf-8")  # nunca perde a chave


def test_valor_invalido_continua_recusado_com_cofre(falso: CofreFalso) -> None:
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: "a b\nc=d"}) is False
    assert falso.itens == {}


def test_caminho_explicito_ignora_o_cofre(falso: CofreFalso, tmp_path: Path) -> None:
    arquivo = tmp_path / "x.env"
    assert armazenamento.salvar_segredos({armazenamento.GEMINI_API_KEY: GEMINI}, arquivo)
    assert falso.itens == {}
    assert GEMINI in arquivo.read_text(encoding="utf-8")


# ---------------------------------------------------------------- leitura / config
def test_leitura_junta_env_e_cofre_e_o_cofre_vale_mais(falso: CofreFalso) -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text("GEMINI_API_KEY=antiga_no_arquivo_123\nELEVENLABS_VOICE_ID=Voz1\n", "utf-8")
    falso.itens["Jarvis/GEMINI_API_KEY"] = GEMINI
    valores = armazenamento.ler_env_usuario()
    assert valores["GEMINI_API_KEY"] == GEMINI
    assert valores["ELEVENLABS_VOICE_ID"] == "Voz1"


def test_settings_le_a_chave_do_cofre(falso: CofreFalso) -> None:
    falso.itens["Jarvis/GEMINI_API_KEY"] = GEMINI
    settings = Settings.from_env(exigir_chave=False)
    assert settings.api_key == GEMINI
    assert settings.api_key_source == "usuario"


def test_ambiente_continua_valendo_mais_que_o_cofre(
    falso: CofreFalso, monkeypatch: pytest.MonkeyPatch
) -> None:
    falso.itens["Jarvis/GEMINI_API_KEY"] = GEMINI
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyDO_AMBIENTE_1234567890")
    settings = Settings.from_env(exigir_chave=False)
    assert settings.api_key == "AIzaSyDO_AMBIENTE_1234567890"
    assert settings.api_key_source == "ambiente"


def test_settings_com_env_explicito_ignora_o_cofre(falso: CofreFalso, tmp_path: Path) -> None:
    falso.itens["Jarvis/GEMINI_API_KEY"] = GEMINI
    vazio = tmp_path / "vazio.env"
    vazio.write_text("", encoding="utf-8")
    settings = Settings.from_env(exigir_chave=False, env_usuario=vazio, env_file=vazio)
    assert settings.api_key == ""


# ---------------------------------------------------------------- migracao
def test_migracao_move_as_chaves_e_limpa_o_env(falso: CofreFalso) -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(
        f"# cab\nGEMINI_API_KEY={GEMINI}\nELEVENLABS_API_KEY={ELEVEN}\nELEVENLABS_VOICE_ID=Voz1\n",
        encoding="utf-8",
    )
    movidas = armazenamento.migrar_segredos_para_cofre()
    assert movidas == ["ELEVENLABS_API_KEY", "GEMINI_API_KEY"]
    assert falso.itens["Jarvis/GEMINI_API_KEY"] == GEMINI
    assert falso.itens["Jarvis/ELEVENLABS_API_KEY"] == ELEVEN
    texto = _env().read_text(encoding="utf-8")
    assert GEMINI not in texto and ELEVEN not in texto
    assert "ELEVENLABS_VOICE_ID=Voz1" in texto and "# cab" in texto
    assert Settings.from_env(exigir_chave=False).api_key == GEMINI  # segue funcionando


def test_migracao_repetida_nao_faz_nada(falso: CofreFalso) -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == ["GEMINI_API_KEY"]
    assert armazenamento.migrar_segredos_para_cofre() == []
    assert falso.itens["Jarvis/GEMINI_API_KEY"] == GEMINI


def test_migracao_falha_no_cofre_mantem_a_chave_no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cofre, "_backend", CofreFalso(recusar={"GEMINI_API_KEY"}))
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == []
    assert GEMINI in _env().read_text(encoding="utf-8")


def test_migracao_nao_confia_no_cofre_que_nao_devolve_o_valor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Amnesico(CofreFalso):
        def ler(self, alvo: str) -> str | None:
            return None  # aceita gravar mas nao devolve

    monkeypatch.setattr(cofre, "_backend", Amnesico())
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == []
    assert GEMINI in _env().read_text(encoding="utf-8")  # so limpa o .env depois de conferir


def test_migracao_ignora_texto_de_exemplo(falso: CofreFalso) -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text("GEMINI_API_KEY=cole_sua_chave_aqui\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == []
    assert falso.itens == {}


def test_migracao_valor_do_env_vence_o_do_cofre(falso: CofreFalso) -> None:
    falso.itens["Jarvis/GEMINI_API_KEY"] = "AIzaSyVELHA_no_cofre_123456789"
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == ["GEMINI_API_KEY"]
    assert falso.itens["Jarvis/GEMINI_API_KEY"] == GEMINI


def test_migracao_sem_cofre_nao_mexe_no_env() -> None:
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    assert armazenamento.migrar_segredos_para_cofre() == []
    assert GEMINI in _env().read_text(encoding="utf-8")


def test_nenhum_valor_aparece_no_log(falso: CofreFalso, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    _env().parent.mkdir(parents=True, exist_ok=True)
    _env().write_text(f"GEMINI_API_KEY={GEMINI}\n", encoding="utf-8")
    armazenamento.migrar_segredos_para_cofre()
    armazenamento.salvar_segredos({armazenamento.ELEVENLABS_API_KEY: ELEVEN})
    assert GEMINI not in caplog.text and ELEVEN not in caplog.text


# ---------------------------------------------------------------- Windows de verdade
@pytest.mark.skipif(
    sys.platform != "win32", reason="Gerenciador de Credenciais so existe no Windows"
)
def test_cofre_real_do_windows_grava_le_e_apaga(monkeypatch: pytest.MonkeyPatch) -> None:
    real = cofre._criar_backend_padrao()
    assert real is not None
    servico = f"JarvisTeste-{uuid.uuid4().hex}"  # nome exclusivo: nunca toca nas chaves reais
    monkeypatch.setattr(cofre, "_backend", real)
    monkeypatch.setattr(cofre, "SERVICO", servico)
    try:
        assert cofre.ler("GEMINI_API_KEY") is None
        assert cofre.gravar("GEMINI_API_KEY", GEMINI) is True
        assert cofre.ler("GEMINI_API_KEY") == GEMINI
        assert cofre.gravar("GEMINI_API_KEY", ELEVEN) is True  # sobrescreve
        assert cofre.ler("GEMINI_API_KEY") == ELEVEN
    finally:
        assert cofre.apagar("GEMINI_API_KEY") is True
    assert cofre.ler("GEMINI_API_KEY") is None
    assert cofre.apagar("GEMINI_API_KEY") is True  # apagar o que nao existe tambem e sucesso
