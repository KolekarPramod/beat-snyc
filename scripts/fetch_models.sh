#!/usr/bin/env bash
# Download the optional object-detection model used by the AI Smart Clip Extractor
# (YOLOX-S, COCO 80 classes, Apache-2.0, from the OpenCV Model Zoo; ~36 MB, runs on CPU via OpenCV DNN).
# Without it the extractor still works – only object tags (vehicles, people count, animals …) are missing.
source "$(dirname "$0")/_common.sh"
URL="https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_yolox/object_detection_yolox_2022nov.onnx"
SHA256="c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
DEST="${BS_OBJECT_MODEL:-$BS_STORAGE_DIR/models/yolox_s.onnx}"

if [[ -f "$DEST" ]] && echo "$SHA256  $DEST" | sha256sum -c --status; then
  c_green "Object detection model already installed: $DEST"
  exit 0
fi
mkdir -p "$(dirname "$DEST")"
echo "== Downloading YOLOX-S (OpenCV Model Zoo) → $DEST"
curl -fL --retry 3 -o "$DEST.part" "$URL"
if ! echo "$SHA256  $DEST.part" | sha256sum -c --status; then
  rm -f "$DEST.part"
  c_red "Checksum mismatch – download rejected"
  exit 1
fi
mv "$DEST.part" "$DEST"
c_green "Installed $DEST"
