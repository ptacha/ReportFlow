"""CSV dialect detection cannot inspect records beyond an admitted sample budget."""
import pytest

from app.csv_auto_format import _sample_records, detect_auto_csv_format


def quoted_prefix(records):
    return '"ID";"Text"\n'+''.join(f'"{index}";"A;B"\n' for index in range(1,records))


def test_one_record_budget_does_not_read_broken_second_record_or_guess_header():
    text=quoted_prefix(1)+'"unfinished'
    assert _sample_records(text,';','"',max_records=1)==[['ID','Text']]
    with pytest.raises(ValueError,match='CSV-Format|Kopfzeile'):
        detect_auto_csv_format(text.encode(),max_records=1)


@pytest.mark.parametrize('maximum',[2,40])
def test_broken_record_after_admitted_prefix_cannot_change_detected_format(maximum):
    prefix=quoted_prefix(maximum)
    baseline=detect_auto_csv_format(prefix.encode(),max_records=maximum)
    actual=detect_auto_csv_format((prefix+'"unfinished').encode(),max_records=maximum)
    assert actual==baseline
    assert (actual.delimiter,actual.quote_character,actual.header_mode,actual.columns,actual.sampled_records)==(';','"','first_row',2,maximum)


def test_multiline_quoted_field_is_one_record_with_bounded_detector():
    text='"ID";"Text"\n"1";"first\nsecond;line"\n"unfinished'
    detected=detect_auto_csv_format(text.encode(),max_records=2)
    assert (detected.delimiter,detected.quote_character,detected.columns,detected.sampled_records)==(';','"',2,2)


def test_blank_record_consumes_explicit_budget_before_broken_third_record():
    text='ID;Text\n\n"unfinished'
    assert _sample_records(text,';','"',max_records=2)==[['ID','Text']]
    with pytest.raises(ValueError):detect_auto_csv_format(text.encode(),max_records=2)


def test_one_column_fallback_is_also_bounded():
    detected=detect_auto_csv_format(b'Name\nAlpha\n"unfinished',max_records=2)
    assert (detected.columns,detected.header_mode,detected.sampled_records)==(1,'first_row',2)


def test_unsupported_separator_probe_stops_before_invalid_tail():
    with pytest.raises(ValueError,match='wird nicht unterstützt'):
        detect_auto_csv_format(b'Name~Code\nAlpha~1\n"unfinished',max_records=2)


def test_single_quote_fallback_trial_does_not_read_beyond_budget():
    detected=detect_auto_csv_format(b"'Name'\n'Alpha'\n'unfinished",max_records=2)
    assert (detected.quote_character,detected.columns,detected.header_mode,detected.sampled_records)==("'",1,'first_row',2)


def test_default_keeps_fifty_record_sampling_and_optional_none_compatibility():
    raw=quoted_prefix(60).encode()
    default=detect_auto_csv_format(raw)
    assert (default.delimiter,default.quote_character,default.header_mode,default.columns,default.sampled_records)==(';','"','first_row',2,50)
    assert detect_auto_csv_format(raw,max_records=None)==default
    assert detect_auto_csv_format(raw,max_records=100)==default


@pytest.mark.parametrize('prefix,tail',[
    ('ID;Text\n1;Alpha\n',"'2';'Beta'\n"),
    ('Name\nAlpha\n',"'Beta'\n"),
])
def test_quote_syntax_only_beyond_budget_cannot_flip_quote_choice(prefix,tail):
    expected=detect_auto_csv_format(prefix.encode(),max_records=2)
    actual=detect_auto_csv_format((prefix+tail).encode(),max_records=2)
    assert actual==expected
    assert actual.quote_character=='"'
