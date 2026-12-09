import numpy as np

from app.services.images import ROI_FILL, bbox_to_crop, crop_to_roi


def test_crop_to_roi_no_roi():
    img = np.zeros((100, 200, 3), np.uint8)
    out, crop = crop_to_roi(img, None)
    assert out is img and crop is None


def test_crop_to_roi_rect_and_mask():
    img = np.full((100, 200, 3), 255, np.uint8)
    roi = [[0.25, 0.0], [0.75, 0.0], [0.75, 1.0], [0.25, 1.0]]
    out, crop = crop_to_roi(img, roi)
    assert crop == [0.25, 0.0, 0.75, 1.0]
    assert out.shape == (100, 100, 3)
    assert (img == 255).all()  # asl kadr o'zgarmaydi


def test_crop_to_roi_triangle_masks_outside():
    img = np.full((200, 200, 3), 255, np.uint8)
    roi = [[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]
    out, crop = crop_to_roi(img, roi)
    assert crop is None  # to'rtburchak butun kadr
    assert tuple(out[190, 190]) == ROI_FILL
    assert tuple(out[10, 10]) == (255, 255, 255)
    assert (img == 255).all()


def test_bbox_to_crop():
    crop = [0.25, 0.0, 0.75, 1.0]
    assert np.allclose(bbox_to_crop([0.4, 0.2, 0.6, 0.4], crop), [0.3, 0.2, 0.7, 0.4])
    # qisman: qirqiladi
    assert np.allclose(bbox_to_crop([0.2, 0.0, 0.3, 0.5], crop), [0.0, 0.0, 0.1, 0.5])
    # tashqarida yoki juda kam ko'rinadi
    assert bbox_to_crop([0.0, 0.0, 0.2, 0.5], crop) is None
    assert bbox_to_crop([0.1, 0.0, 0.26, 0.5], crop) is None
    assert bbox_to_crop([0.1, 0.1, 0.2, 0.2], None) == [0.1, 0.1, 0.2, 0.2]
