import tomllib

def translateLang(path="lang", lang="ru_ru"):
    with open(f"data/lang/{lang}.toml", "rb") as f:
        data = tomllib.load(f)
    return data[path]