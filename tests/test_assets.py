from e2mc.sources import assets


def test_generate_image_dimensions():
    img = assets.generate_image(640, 360, seed=11)
    assert img.size == (640, 360)


def test_generate_image_deterministic():
    a = assets.generate_image(64, 64, seed=7)
    b = assets.generate_image(64, 64, seed=7)
    assert a.size == b.size
    assert list(a.getdata()) == list(b.getdata())


def test_generate_audio_length():
    data = assets.generate_audio(6.0, sample_rate=44100)
    assert len(data) == 6 * 44100 * 2
