#!/bin/bash
# 构建 dimo-app APK：aapt2 编译资源 → javac 编译 → d8 转 dex → 打包 → 签名
# 用法：ANDROID_SDK=/opt/android-sdk KS_PASS=<你的keystore密码> ./build.sh
set -e
SDK=${ANDROID_SDK:-/opt/android-sdk}
BT=$SDK/build-tools/35.0.0
AJ=$SDK/platforms/android-35/android.jar
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$HERE/app/src/main
OUT=$HERE/build
KS=${KS_PATH:-$HERE/dimo-app.keystore}
KS_PASS=${KS_PASS:-changeme}
KS_ALIAS=${KS_ALIAS:-dimoapp}

rm -rf "$OUT"
mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/res" "$OUT/apk"

echo "== 1. aapt2 compile 资源 =="
"$BT/aapt2" compile --dir "$SRC/res" -o "$OUT/res/res.zip"

echo "== 2. aapt2 link 生成 R.java + 基础 APK =="
"$BT/aapt2" link \
  -o "$OUT/apk/base.apk" \
  -I "$AJ" \
  --manifest "$SRC/AndroidManifest.xml" \
  --java "$OUT/classes" \
  --min-sdk-version 24 --target-sdk-version 34 \
  --version-code 11 --version-name 1.0.10 \
  "$OUT/res/res.zip"

echo "== 3. javac 编译 Java =="
find "$SRC/java" -name "*.java" > "$OUT/sources.txt"
echo "$OUT/classes/com/dimo/app/R.java" >> "$OUT/sources.txt"
# android.jar 里没有 LambdaMetafactory，需要 core-lambda-stubs.jar 提供；
# 且 source/target 8 + bootclasspath 会屏蔽 lambda 支持，改用 classpath 方式。
javac -source 8 -target 8 -encoding UTF-8 \
  -classpath "$AJ:$BT/core-lambda-stubs.jar" \
  -d "$OUT/classes" \
  @"$OUT/sources.txt" 2>&1 | grep -v "^Note:" || true
# javac 失败则中止（上面 || true 是为了过滤 Note，这里补一次校验）
if [ ! -f "$OUT/classes/com/dimo/app/MainActivity.class" ]; then
  echo "JAVAC_FAILED"; exit 1
fi

echo "== 4. d8 转 dex =="
find "$OUT/classes" -name "*.class" > "$OUT/classlist.txt"
"$BT/d8" --release --lib "$AJ" --min-api 24 \
  --output "$OUT/dex" \
  $(cat "$OUT/classlist.txt")

echo "== 5. 把 dex 塞进 APK =="
cp "$OUT/apk/base.apk" "$OUT/apk/unsigned.apk"
(cd "$OUT/dex" && "$BT/aapt" add -f "$OUT/apk/unsigned.apk" classes.dex >/dev/null)

echo "== 6. 对齐 + 签名 =="
"$BT/zipalign" -f 4 "$OUT/apk/unsigned.apk" "$OUT/apk/aligned.apk"
"$BT/apksigner" sign \
  --ks "$KS" --ks-pass "pass:$KS_PASS" --key-pass "pass:$KS_PASS" \
  --ks-key-alias "$KS_ALIAS" \
  --out "$OUT/apk/dimo-app-signed.apk" \
  "$OUT/apk/aligned.apk"

echo "== 7. 验证 =="
"$BT/apksigner" verify --print-certs "$OUT/apk/dimo-app-signed.apk" | head -4
ls -la "$OUT/apk/dimo-app-signed.apk"
echo "BUILD_OK"
