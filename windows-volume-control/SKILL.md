---
name: windows-volume-control
description: Управление громкостью Windows (default playback device) без сторонних утилит — чтение, установка 0-100, ±10%, mute/unmute через CoreAudio IAudioEndpointVolume из PowerShell. Использовать, когда просят «сделай тише/громче», «поставь N процентов», «замьють звук», «какая сейчас громкость».
---

# Управление громкостью Windows (CoreAudio)

## Когда использовать
- «поставь громкость 40», «сделай тише», «громче», «замьють», «включи звук»
- «какая сейчас громкость?»
- любая задача, где нужно программно менять системную громкость

## Готовый скрипт
`scripts/volume.ps1` — самодостаточный, без зависимостей (чистый C# + COM Interop, компилируется на лету через `Add-Type`).
Управляет **default playback device** (то, что выбрано в системе как устройство воспроизведения по умолчанию).

### Установка (один раз)
```bash
mkdir -p "$HOME/AppData/Local/hermes/scripts"
# скопировать содержимое scripts/volume.ps1 скилла в:
# C:\Users\<user>\AppData\Local\hermes\scripts\volume.ps1
```

## Команды
```bash
PS="C:\Users\<user>\AppData\Local\hermes\scripts\volume.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action get
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action set -Value 35
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action up      # +10
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action down    # -10
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action mute
powershell -NoProfile -ExecutionPolicy Bypass -File "$PS" -Action unmute
```

### Вывод
```
volume=100          # целое 0..100
muted=False
```
Для `set/up/down`: печатает `requested=` / `from=` и `actual=`/`to=` — **фактическое** значение после установки (проверка, что применилось).

## Как это работает (если скрипт надо переписать)
1. `MMDeviceEnumerator` (CLSID `BCDE0395-E52F-467C-8E3D-C4579291692E`) → `GetDefaultAudioEndpoint(eRender=0, eMultimedia=1)`.
2. На `IMMDevice` вызвать `Activate` с IID `5CDF2C82-841E-4546-9722-0CF74078229A` (IAudioEndpointVolume).
3. Пропорционально: `Get/SetMasterVolumeLevelScalar(0.0..1.0)` — это и есть ползунок 0-100% в трее.
4. `SetMute(bool, Guid.Empty)` — mute.

**ВАЖНО по vtable:** у `IMMDeviceEnumerator` метод `GetDefaultAudioEndpoint` идёт третьим (после 2 NotImpl). У `IMMDevice` — `Activate` первый. У `IAudioEndpointVolume` порядок строго:
`NotImpl1, NotImpl2, GetChannelCount, SetMasterVolumeLevel, SetMasterVolumeLevelScalar, GetMasterVolumeLevel, GetMasterVolumeLevelScalar, SetChannelVolumeLevel, SetChannelVolumeLevelScalar, GetChannelVolumeLevel, GetChannelVolumeLevelScalar, SetMute, GetMute`.
Сбитый порядок → `AccessViolation` / тихий мусор вместо результата.

Все методы объявлять `[PreserveSig]` где возвращают HRESULT, иначе CLR превратит ненулевой hr в исключение молча/непонятно.

## Pitfalls
- `powershell` в этом окружении — Windows PowerShell 5.1, запускать через `-NoProfile -ExecutionPolicy Bypass -File`. Из git-bash путь в кавычках, обратные слэши ок.
- Не использовать `SendKeys`/`nircmd`/`svcl` — лишние зависимости и фокус-воровство.
- `GetMasterVolumeLevel` (абсолютный, в dB) НЕ равен процентам трея — всегда работать со `Scalar`.
- Скрипт трогает только default device. Для конкретного устройства — нужен `IMMDeviceCollection` + сравнение FriendlyName (расширение, см. ниже).
- Если `GetDefaultAudioEndpoint` вернул hr != 0 (нет активных устройств) — скрипт печатает `ERROR: ... hr=0x...`, не падает молча.
- После записи — `Start-Sleep -Milliseconds 150` перед чтением, иначе можно прочитать старое значение (гонка с аудиодрайвером).

## Проверка (обязательно после установки)
```bash
S="-Action get"
powershell ... -File "$PS" $S          # запомнить исходное
powershell ... -File "$PS" -Action set -Value 35   # actual=35 ?
powershell ... -File "$PS" -Action mute            # muted=True ?
powershell ... -File "$PS" -Action unmute
powershell ... -File "$PS" -Action set -Value <исходное>   # ВЕРНУТЬ КАК БЫЛО
```
Всегда восстанавливать исходную громкость после теста — пользователь может слушать музыку.

## Расширения (если попросят)
- **Per-app громкость**: `IAudioSessionManager2` → `GetSessionEnumerator` → `ISimpleAudioVolume` (те же Get/SetMasterVolume + SetMute, но per-session).
- **Конкретное устройство**: `IMMDeviceEnumerator.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE)` → перебор, `IMMDevice.OpenPropertyStore` → `PKEY_Device_FriendlyName`.
- **Хоткеи**: `RegisterHotKey` через `user32.dll` + тот же вызов SetVolume в цикле сообщений.

## Замечания по окружению
- Хост: Windows 10, terminal = git-bash/MSYS. `powershell` доступен в PATH.
- Скрипт живёт в `C:\Users\<user>\AppData\Local\hermes\scripts\` — переживает сессии, путь стабильный.
