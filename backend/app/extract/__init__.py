"""AI Smart Clip Extractor: find short, high-quality clips inside long source videos.

* ``features`` – dense per-sample signals (cached next to the media) and the object-detection cache
* ``objects``  – optional COCO detector (YOLOX ONNX via OpenCV DNN)
* ``engine``   – pure scoring / selection / tagging (no DB, no I/O)
* ``export``   – frame-accurate FFmpeg cut of the original at full quality
"""
