"""fetch(url): the text of a web page."""


def fetch(url):
    import requests
    from bs4 import BeautifulSoup

    url = str(url)
    response = requests.get(url if "://" in url else f"https://{url}")
    return BeautifulSoup(response.text, "html.parser").body.get_text(" ", strip=True)
