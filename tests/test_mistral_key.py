from jarvis.config import find_secret

KEY = "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"


def test_a_mistral_key_is_caught_when_labelled():
    assert find_secret(f"mistral key: {KEY}") == ("MISTRAL_API_KEY", KEY)
    assert find_secret(f"Here is my Mistral API key {KEY} thanks") == ("MISTRAL_API_KEY", KEY)


def test_random_text_and_other_keys_are_not_mistral():
    assert find_secret(f"the code is {KEY}") is None                      # no label: not guessed
    assert find_secret("mistral is a nice model, isn't it") is None
    assert find_secret("nvapi-" + "x" * 40)[0] == "NVIDIA_API_KEY"
