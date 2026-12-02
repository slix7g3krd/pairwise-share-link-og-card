import pytest
import fullstack.ogcard as mod

CASES = [
    ("ogc_ssr_meta", (1,)),
    ("ogc_anon_view", (1,)),
    ("ogc_card_refresh", (1,)),
    ("ogc_sign_preview", (1,)),
    ("ogc_link_encode", (1,)),
    ("ogc_default_card", (1,)),
    ("load_ogcard", (1,)),
    ("build_ogcard", (1,)),
    ("render_ogcard", (1,)),
    ("validate_ogcard", (1,)),
    ("metrics_ogcard", (1,)),
    ("audit_ogcard", (1,)),
    ("fallback_ogcard", (1,)),
    ("determinism_ogcard", (1,)),
    ("replay_ogcard", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
