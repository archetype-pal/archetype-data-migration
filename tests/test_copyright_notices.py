import pytest

from migration_toolkit.copyright_notices import copyright_notice

CC = "https://creativecommons.org/licenses/by-nc/4.0/"


@pytest.mark.parametrize(
    ("html", "attribution", "rights_statement"),
    [
        (None, "", ""),
        ("<p>&nbsp;</p><!-- none -->", "", ""),
        (
            "<p>&copy; British Library Board.</p>\n<p>All rights reserved.<br>Ask first.</p>",
            "© British Library Board. All rights reserved. Ask first.",
            "",
        ),
        ("<style>p{}</style><p>The <em>N</em>LS</p>", "The NLS", ""),
        ('See <a href="https://www.nls.uk/">the library</a>.', "See the library (https://www.nls.uk/).", ""),
        ('See <a href="https://www.nls.uk/">https://www.nls.uk/</a>', "See https://www.nls.uk/", ""),
        ('Write to <a href="mailto:a@example.org">us</a>', "Write to us (a@example.org)", ""),
        (f'Under a <a href="{CC}">CC licence</a>.', "Under a CC licence.", CC),
        (f'<a href="{CC}"><img alt="CC BY-NC" src="x.png"></a>', "CC BY-NC", CC),
        (f"Under {CC}.", f"Under {CC}.", CC),
        (
            f'<a href="{CC}">One</a> or <a href="https://rightsstatements.org/vocab/InC/1.0/">two</a>',
            f"One ({CC}) or two (https://rightsstatements.org/vocab/InC/1.0/)",
            "",
        ),
        ('<a href="https://www.nls.uk/">Unclosed', "Unclosed (https://www.nls.uk/)", ""),
    ],
)
def test_copyright_notice(html, attribution, rights_statement):
    assert copyright_notice(html) == (attribution, rights_statement)


def test_a_licence_too_long_for_its_field_stays_in_the_text():
    address = CC + "x" * 200

    notice = copyright_notice(f'<a href="{address}">Licence</a>')

    assert notice == (f"Licence ({address})", "")
