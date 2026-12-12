"""Apply the form's initial language before Gradio serializes its first page."""

from .locales import LOCALES


def initialize_form_language(manager, language):
    """Use the same labels on first render and after Gradio rebuilds a control."""
    for name, component in manager.get_elem_iter():
        translations = LOCALES.get(name)
        if not translations:
            continue
        properties = translations.get(language, translations["zh"])
        for key, value in properties.items():
            setattr(component, key, value)
        component.constructor_args.update(properties)


def bit_choices(bits, language="zh"):
    off = {"zh": "不量化", "en": "Off", "ru": "Выкл.", "ko": "사용 안 함", "ja": "使用しない"}
    return [(off.get(language, "Off") if bit == "none" else f"{bit}-bit", bit) for bit in bits]
