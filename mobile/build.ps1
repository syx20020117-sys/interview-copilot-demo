# Run with PowerShell 7 and JDK 11 on Windows. Build tools stay in work/.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
$src = Join-Path $PSScriptRoot "android"
$sdk = Join-Path $root "work/mobile-sdk"
$out = Join-Path $root "outputs"
$build = Join-Path $sdk ("build-" + [guid]::NewGuid().ToString("N").Substring(0,8))
New-Item -ItemType Directory -Force $sdk,$out,"$build/classes","$build/assets","$build/dex" | Out-Null

function Invoke-BuildStep($program) {
    & $program @args
    if ($LASTEXITCODE -ne 0) { throw "$program failed with $LASTEXITCODE" }
}
function Get-Dependency($url, $sha256, $marker) {
    $path = Join-Path $sdk (Split-Path $url -Leaf)
    if (!(Test-Path $path)) { Invoke-BuildStep curl.exe -fsSL --retry 2 -o $path $url }
    if ((Get-FileHash $path).Hash -ne $sha256) { throw "Invalid download: $path" }
    if ($marker -and !(Test-Path "$sdk/$marker")) {
        Invoke-BuildStep tar.exe -xf $path -C $sdk
    }
}
$google = "https://dl.google.com/android/repository"
$maven = "https://repo.maven.apache.org/maven2/com/squareup"
Get-Dependency "$google/platform-35_r02.zip" "0988CACAD01B38A18A47BAC14A0695F246BC76C1B06C0EEB8EB0DC825AB0C8E0" "android-35/android.jar"
Get-Dependency "$google/build-tools_r35_windows.zip" "5753C679A1B90BCF6FBC9945A2CE39DFB9E74F1DF0831A1E1866AE5B594326F0" "android-15/aapt2.exe"
Get-Dependency "$maven/okhttp3/okhttp/3.14.9/okhttp-3.14.9.jar" "2570FAB55515CBF881D7A4CEEF49FC515490BC027057E666776A2832465AECA0"
Get-Dependency "$maven/okio/okio/1.17.2/okio-1.17.2.jar" "F80CE42D2FFAC47AD4C47E1D6F980D604D247CEB1A886705CF4581AB0C9FE2B8"
Get-Dependency "https://www.apache.org/licenses/LICENSE-2.0.txt" "CFC7749B96F63BD31C3C42B5C471BF756814053E847C10F3EB003417BC523D30"

$tools = "$sdk/android-15"
$android = "$sdk/android-35/android.jar"
$http = "$sdk/okhttp-3.14.9.jar"
$ioJar = "$sdk/okio-1.17.2.jar"
$javaFiles = (Get-ChildItem "$src/src/*.java").FullName
Copy-Item "$src/assets/*","$root/LICENSE","$sdk/LICENSE-2.0.txt" -Destination "$build/assets"
"OkHttp 3.14.9 and Okio 1.17.2, Copyright Square, Inc. Licensed under Apache License 2.0 (LICENSE-2.0.txt)." |
    Set-Content "$build/assets/NOTICE.txt"
Push-Location $build
try {
    Invoke-BuildStep javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$tools/core-lambda-stubs.jar;$android" -classpath "$http;$ioJar" -d classes @javaFiles
    Invoke-BuildStep jar cf app.jar -C classes .
    Invoke-BuildStep java -cp "$tools/lib/d8.jar" com.android.tools.r8.D8 --min-api 26 --lib $android --output dex app.jar $http $ioJar
    Invoke-BuildStep "$tools/aapt2.exe" compile --dir ../../../mobile/android/res -o resources.zip
    Invoke-BuildStep "$tools/aapt2.exe" link -I ../android-35/android.jar --manifest ../../../mobile/android/AndroidManifest.xml -A assets -o app.apk resources.zip
    Invoke-BuildStep jar uf app.apk -C dex classes.dex
    Invoke-BuildStep "$tools/zipalign.exe" -f 4 app.apk aligned.apk

    # Keep both files for future in-place updates. Never add them to the APK.
    $key = "$sdk/mobile.p12"
    $pass = "$sdk/mobile.pass"
    if (!(Test-Path $key)) {
        $random = [byte[]]::new(32)
        [Security.Cryptography.RandomNumberGenerator]::Fill($random)
        [Convert]::ToBase64String($random) | Set-Content $pass -Encoding ascii
        Invoke-BuildStep keytool -genkeypair -keystore $key -storetype PKCS12 "-storepass:file" $pass -alias mobile -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Interview Copilot Mobile"
    }
    $apk = "$out/InterviewCopilot-Android.apk"
    Invoke-BuildStep java -jar "$tools/lib/apksigner.jar" sign --ks $key --ks-pass "file:$pass" --out signed.apk aligned.apk
    Invoke-BuildStep java -jar "$tools/lib/apksigner.jar" verify --verbose signed.apk
    Invoke-BuildStep "$tools/zipalign.exe" -c 4 signed.apk
    Copy-Item signed.apk $apk
    Write-Output "APK: $apk"
} finally { Pop-Location }




