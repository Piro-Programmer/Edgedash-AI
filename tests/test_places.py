import pytest

from edgedash.places import country_of, matches_place, remote_open_to


@pytest.mark.parametrize("location", [
    "India", "Remote - India", "Bengaluru", "Bangalore, IND", "IN - Bangalore",
    "Bengaluru-VTP, India", "Gurgaon", "Pune, Maharashtra, India", "Singapore, Mumbai",
])
def test_anywhere_in_india_matches_india(location):
    assert matches_place(location, "India")


@pytest.mark.parametrize("location", [
    "Indianapolis, Indiana", "Berlin", "Remote - Germany", "", None,
    "British Indian Ocean Territory",
])
def test_other_places_do_not_match_india(location):
    assert not matches_place(location, "India")


def test_city_target_matches_either_spelling_but_not_other_cities():
    assert matches_place("Bengaluru, Karnataka", "bangalore")
    assert matches_place("Bangalore", "Bengaluru, India")
    assert not matches_place("Mumbai", "Bengaluru")


def test_country_of():
    assert country_of("bangalore") == "india"
    assert country_of("India") == "india"
    assert country_of("Berlin") is None


def test_remote_is_open_only_when_the_location_allows_it():
    assert remote_open_to("Remote", "India")
    assert remote_open_to(None, "India")
    assert remote_open_to("Worldwide", "India")
    assert remote_open_to("Remote - India", "Pune")
    assert not remote_open_to("Berlin", "India")
    assert not remote_open_to("Remote - US", "India")
