<#
  Printer One-Click Installer - 설치 스크립트 (Windows PowerShell 5.1+)
  생성기가 만든 config.json 과 드라이버 폴더를 사용해 다음을 자동 수행한다.
    환경 확인 → 기존 드라이버 검색(재사용) → 드라이버 등록 → 포트 준비 → 프린터 등록 → 이름 적용 → 기본 프린터 → 결과 확인
  실행 예)
    install.ps1                                # 설치
    install.ps1 -Action status                 # 상태 확인
    install.ps1 -Action rename -NewName "새 이름"
    install.ps1 -Action setip  -Ip 192.168.0.77
    install.ps1 -Action repair                 # 실패 단계부터 재시도
    install.ps1 -Action remove                 # 프린터 제거(드라이버는 유지)
    install.ps1 -Action reinstall              # 제거 후 재설치
    install.ps1 -Action menu                   # 관리 메뉴
#>
[CmdletBinding()]
param(
    [string]$PackageRoot = $PSScriptRoot,
    [ValidateSet('install', 'repair', 'reinstall', 'rename', 'setip', 'remove', 'status', 'menu', 'testpage')]
    [string]$Action = 'install',
    [string]$NewName = '',
    [string]$Ip = '',
    [switch]$Quiet,
    [switch]$Resume,
    [switch]$TestPage,
    [switch]$NoDefault
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# ---------------------------------------------------------------------------
# 설정/상태
# ---------------------------------------------------------------------------
$script:PackageRoot = (Resolve-Path $PackageRoot).Path
$cfgPath = Join-Path $script:PackageRoot 'config.json'
if (-not (Test-Path $cfgPath)) { Write-Host "config.json 이 없습니다: $cfgPath" -ForegroundColor Red; exit 2 }
$script:Cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json

$script:Slug = ($script:Cfg.printer_name -replace '[\\/:*?"<>|]', '_')
$script:StateDir = Join-Path $env:ProgramData ("PrinterOneClick\" + $script:Slug)
$script:LogDir = Join-Path $env:ProgramData 'PrinterOneClick\logs'
New-Item -ItemType Directory -Force -Path $script:StateDir, $script:LogDir | Out-Null
$script:LogFile = Join-Path $script:LogDir ("{0}_{1}.log" -f $script:Slug, (Get-Date -Format 'yyyyMMdd_HHmmss'))
$script:StatePath = Join-Path $script:StateDir 'state.json'
$script:State = @{ printer_name = $script:Cfg.printer_name; steps = @{}; created = @{} }
if (Test-Path $script:StatePath) {
    try {
        $old = Get-Content -LiteralPath $script:StatePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $script:State.printer_name = $old.printer_name
        $old.steps.PSObject.Properties | ForEach-Object { $script:State.steps[$_.Name] = @{ status = $_.Value.status; message = $_.Value.message } }
        $old.created.PSObject.Properties | ForEach-Object { $script:State.created[$_.Name] = $_.Value }
    } catch { }
}

function Save-State {
    ($script:State | ConvertTo-Json -Depth 6) | Set-Content -LiteralPath $script:StatePath -Encoding UTF8
}

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = "[{0}] [{1}] {2}" -f (Get-Date -Format 'HH:mm:ss'), $Level, $Message
    $color = switch ($Level) { 'OK' { 'Green' } 'WARN' { 'Yellow' } 'FAIL' { 'Red' } 'STEP' { 'Cyan' } default { 'Gray' } }
    Write-Host $line -ForegroundColor $color
    try { Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8 } catch { }
}

$script:StepIndex = 0
$script:Failed = $null
function Invoke-Step {
    param([string]$Name, [string]$Title, [scriptblock]$Body)
    $script:StepIndex++
    if ($script:Failed) { return }
    $prev = $script:State.steps[$Name]
    if ($Resume -and $prev -and $prev.status -eq 'ok') {
        Write-Log ("[{0}] {1} - 이전 성공 단계, 건너뜀" -f $script:StepIndex, $Title) 'OK'
        return
    }
    Write-Log ("[{0}] {1}" -f $script:StepIndex, $Title) 'STEP'
    try {
        $msg = & $Body
        $script:State.steps[$Name] = @{ status = 'ok'; message = [string]$msg }
        if ($msg) { Write-Log ("    -> {0}" -f $msg) 'OK' } else { Write-Log '    -> 완료' 'OK' }
    } catch {
        $err = $_.Exception.Message
        $script:State.steps[$Name] = @{ status = 'fail'; message = $err }
        $script:Failed = @{ index = $script:StepIndex; name = $Name; title = $Title; error = $err }
        Write-Log ("    -> 실패: {0}" -f $err) 'FAIL'
        if ($_.ScriptStackTrace) { try { Add-Content -LiteralPath $script:LogFile -Value $_.ScriptStackTrace -Encoding UTF8 } catch { } }
    }
    Save-State
}

# ---------------------------------------------------------------------------
# 도우미
# ---------------------------------------------------------------------------
function Get-DriverName { [string]$script:Cfg.driver.name }
function Get-InfPath { Join-Path $script:PackageRoot ([string]$script:Cfg.driver.inf) }
function Get-PrinterNameCurrent {
    if ($script:State.printer_name) { return [string]$script:State.printer_name }
    return [string]$script:Cfg.printer_name
}
function Test-TcpPort {
    param([string]$HostName, [int]$Port = 9100, [int]$TimeoutMs = 2000)
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $ar = $c.BeginConnect($HostName, $Port, $null, $null)
        $ok = $ar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if ($ok -and $c.Connected) { $c.Close(); return $true }
        $c.Close(); return $false
    } catch { return $false }
}
function Compare-Version { param([string]$A, [string]$B)
    try { return ([version]$A).CompareTo([version]$B) } catch { return 0 }
}
function Get-ExactPrinterDriver {
    param([string[]]$Names)
    foreach ($n in $Names) {
        $d = Get-PrinterDriver -Name $n -ErrorAction SilentlyContinue | Where-Object { $_.PrinterEnvironment -eq 'Windows x64' } | Select-Object -First 1
        if ($d) { return $d }
    }
    return $null
}
function Get-DriverStoreEntry {
    # 대상 PC Driver Store 에 같은 INF(원본 이름) 가 이미 있으면 반환
    $infName = [System.IO.Path]::GetFileName((Get-InfPath))
    try {
        $entries = Get-WindowsDriver -Online -ErrorAction Stop | Where-Object {
            $_.ClassName -eq 'Printer' -and ([System.IO.Path]::GetFileName($_.OriginalFileName)) -ieq $infName
        }
        return $entries | Sort-Object Version -Descending | Select-Object -First 1
    } catch { return $null }
}
function Add-TcpIpPort {
    param([string]$PortName, [string]$HostAddress, [int]$PortNumber = 9100, [string]$Protocol = 'RAW')
    if (Get-PrinterPort -Name $PortName -ErrorAction SilentlyContinue) { return "포트 '$PortName' 이미 존재 - 재사용" }
    try {
        $p = ([wmiclass]'Win32_TCPIPPrinterPort').CreateInstance()
        $p.Name = $PortName
        $p.Protocol = $(if ($Protocol -eq 'LPR') { 2 } else { 1 })
        $p.HostAddress = $HostAddress
        $p.PortNumber = $PortNumber
        if ($Protocol -eq 'LPR') { $p.Queue = 'lp' }
        $p.SNMPEnabled = $false
        $p.Put() | Out-Null
        return "포트 '$PortName' 생성(WMI, SNMP 끔)"
    } catch {
        Add-PrinterPort -Name $PortName -PrinterHostAddress $HostAddress -PortNumber $PortNumber -ErrorAction Stop
        return "포트 '$PortName' 생성(Add-PrinterPort)"
    }
}
function Get-UsbPrinters {
    # USBPRINT 열거 장치 목록: HWID, 포트, 존재 여부
    $out = @()
    $root = 'HKLM:\SYSTEM\CurrentControlSet\Enum\USBPRINT'
    if (-not (Test-Path $root)) { return $out }
    $present = @{}
    try { Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'USBPRINT\*' } | ForEach-Object { $present[$_.InstanceId.ToUpper()] = $_ } } catch { }
    foreach ($dev in Get-ChildItem $root -ErrorAction SilentlyContinue) {
        foreach ($inst in Get-ChildItem $dev.PSPath -ErrorAction SilentlyContinue) {
            $props = Get-ItemProperty $inst.PSPath -ErrorAction SilentlyContinue
            $dp = Get-ItemProperty (Join-Path $inst.PSPath 'Device Parameters') -ErrorAction SilentlyContinue
            $port = $null
            if ($dp) {
                if ($dp.PSObject.Properties['PortName']) { $port = $dp.PortName }
                elseif ($dp.PSObject.Properties['Port Name']) { $port = $dp.'Port Name' }
                elseif ($dp.PSObject.Properties['Base Name'] -and $dp.PSObject.Properties['Port Number']) { $port = '{0}{1:000}' -f $dp.'Base Name', [int]$dp.'Port Number' }
            }
            if (-not $port -and $inst.PSChildName -match '(USB\d{3})') { $port = $Matches[1] }
            $instId = ('USBPRINT\{0}\{1}' -f $dev.PSChildName, $inst.PSChildName)
            $out += [pscustomobject]@{
                InstanceId  = $instId
                HardwareIds = @($props.HardwareID) + @($props.CompatibleIDs)
                Port        = $port
                Present     = $present.ContainsKey($instId.ToUpper())
                Description = $props.DeviceDesc
            }
        }
    }
    return $out
}
function Set-DefaultPrinterForUsers {
    param([string]$Name)
    # 1) 현재 (관리자) 사용자
    try {
        New-Item -Path 'HKCU:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Windows' -Force | Out-Null
        Set-ItemProperty -Path 'HKCU:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Windows' -Name 'LegacyDefaultPrinterMode' -Value 1 -Type DWord
        (New-Object -ComObject WScript.Network).SetDefaultPrinter($Name)
    } catch { Write-Log ("현재 사용자 기본 프린터 설정 실패: {0}" -f $_.Exception.Message) 'WARN' }
    # 2) 로그인된 콘솔 사용자(권한 상승 계정이 다를 때)
    try {
        $console = (Get-CimInstance Win32_ComputerSystem).UserName
        if ($console) {
            $sid = (New-Object System.Security.Principal.NTAccount($console)).Translate([System.Security.Principal.SecurityIdentifier]).Value
            $cur = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
            if ($sid -ne $cur) {
                if (-not (Get-PSDrive HKU -ErrorAction SilentlyContinue)) { New-PSDrive -Name HKU -PSProvider Registry -Root HKEY_USERS | Out-Null }
                $key = "HKU:\$sid\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Windows"
                if (Test-Path "HKU:\$sid") {
                    New-Item -Path $key -Force | Out-Null
                    Set-ItemProperty -Path $key -Name 'LegacyDefaultPrinterMode' -Value 1 -Type DWord
                    $port = (Get-Printer -Name $Name).PortName
                    Set-ItemProperty -Path $key -Name 'Device' -Value ("{0},winspool,{1}" -f $Name, $port)
                }
            }
        }
    } catch { Write-Log ("콘솔 사용자 기본 프린터 설정 실패: {0}" -f $_.Exception.Message) 'WARN' }
}

# ---------------------------------------------------------------------------
# 설치 단계
# ---------------------------------------------------------------------------
function Invoke-Install {
    $cfg = $script:Cfg
    $script:DriverReady = $false
    $script:PortName = $null
    $script:UsbPending = $false

    Write-Host ''
    Write-Host ('  모델        : {0}' -f $cfg.model)
    Write-Host ('  프린터 이름 : {0}' -f (Get-PrinterNameCurrent))
    Write-Host ('  연결        : {0}{1}' -f $cfg.connection, $(if ($cfg.connection -eq 'network') { " ($($cfg.ip):$($cfg.port))" } else { '' }))
    Write-Host ('  드라이버    : {0}  ({1})' -f $cfg.driver.name, $cfg.driver.inf)
    Write-Host ('  로그        : {0}' -f $script:LogFile)
    Write-Host ''

    Invoke-Step 'env' 'Windows 환경 확인' {
        $os = [Environment]::OSVersion.Version
        if ($os.Major -lt 10) { throw "Windows 10/11 이 필요합니다 (현재 $os)" }
        if (-not [Environment]::Is64BitOperatingSystem) {
            $archs = @($cfg.driver.arch)
            if (-not ($archs -contains 'x86' -or $archs -contains 'all')) { throw '32비트 Windows 입니다. 이 패키지는 64비트 드라이버만 포함합니다.' }
        }
        if ($PSVersionTable.PSVersion.Major -lt 5) { throw "PowerShell 5.1 이상이 필요합니다 (현재 $($PSVersionTable.PSVersion))" }
        $id = [System.Security.Principal.WindowsIdentity]::GetCurrent()
        $isAdmin = (New-Object System.Security.Principal.WindowsPrincipal($id)).IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)
        if (-not $isAdmin) { throw '관리자 권한이 필요합니다.' }
        if (-not (Test-Path (Get-InfPath))) { throw "패키지에 INF 가 없습니다: $(Get-InfPath)" }
        $build = $os.Build
        "Windows $($os.Major) build $build, 64bit=$([Environment]::Is64BitOperatingSystem), PS $($PSVersionTable.PSVersion)"
    }

    Invoke-Step 'spooler' '인쇄 스풀러 서비스 확인' {
        $s = Get-Service Spooler
        if ($s.Status -ne 'Running') { Start-Service Spooler; Start-Sleep -Seconds 2 }
        "Spooler: $((Get-Service Spooler).Status)"
    }

    Invoke-Step 'find_driver' '기존 드라이버 검색 (Driver Store 재사용)' {
        $names = @((Get-DriverName)) + @($cfg.compat_driver_names) | Select-Object -Unique
        $d = Get-ExactPrinterDriver -Names $names
        if ($d) {
            $script:DriverReady = $true
            $script:ResolvedDriverName = $d.Name
            return "설치된 프린터 드라이버 재사용: '$($d.Name)' v$($d.DriverVersion) (중복 설치 생략)"
        }
        $store = Get-DriverStoreEntry
        if ($store) {
            $cmp = Compare-Version ([string]$store.Version) ([string]$cfg.driver.version)
            if ($cmp -ge 0) {
                $script:StoreInf = $store.Driver   # oemNN.inf
                return "Driver Store 에 동일 INF 존재 ($($store.Driver), v$($store.Version)) - 파일 복사 없이 등록 예정"
            }
            return "Driver Store 의 버전($($store.Version))이 낮아 패키지 버전($($cfg.driver.version))으로 갱신 예정"
        }
        '호환 드라이버 없음 - 패키지 드라이버를 설치합니다'
    }

    Invoke-Step 'stage_driver' '드라이버 등록 (Driver Store 에 추가)' {
        if ($script:DriverReady) { return '생략(기존 드라이버 재사용)' }
        if ($script:StoreInf) { return "생략(Driver Store 의 $($script:StoreInf) 사용)" }
        $inf = Get-InfPath
        $p = Start-Process -FilePath "$env:SystemRoot\System32\pnputil.exe" -ArgumentList @('/add-driver', "`"$inf`"", '/install') -Wait -PassThru -NoNewWindow
        $rc = $p.ExitCode
        if ($rc -notin 0, 259, 3010) {
            # 서명/호환성 문제 등. 자세한 원인은 setupapi.dev.log
            throw "pnputil 실패 (코드 $rc). 서명되지 않았거나 이 Windows 와 호환되지 않는 드라이버일 수 있습니다. 로그: $env:SystemRoot\INF\setupapi.dev.log"
        }
        if ($rc -eq 3010) { Write-Log '드라이버 등록 후 재부팅이 권장됩니다.' 'WARN' }
        "pnputil 코드 $rc"
    }

    Invoke-Step 'register_driver' '프린터 드라이버 등록 (Print Spooler)' {
        if ($script:DriverReady) { return '생략(기존 드라이버 재사용)' }
        $name = Get-DriverName
        $ok = $false
        try { Add-PrinterDriver -Name $name -ErrorAction Stop; $ok = $true } catch { Write-Log ("Add-PrinterDriver(이름) 실패: {0}" -f $_.Exception.Message) 'WARN' }
        if (-not $ok) {
            $infArg = $(if ($script:StoreInf) { Join-Path $env:SystemRoot ("INF\" + $script:StoreInf) } else { Get-InfPath })
            try { Add-PrinterDriver -Name $name -InfPath $infArg -ErrorAction Stop; $ok = $true } catch { Write-Log ("Add-PrinterDriver(INF) 실패: {0}" -f $_.Exception.Message) 'WARN' }
        }
        if (-not $ok) {
            $infArg = Get-InfPath
            $p = Start-Process -FilePath "$env:SystemRoot\System32\rundll32.exe" -ArgumentList @('printui.dll,PrintUIEntry', '/ia', '/m', "`"$name`"", '/f', "`"$infArg`"", '/h', 'x64', '/v', '"Type 3 - User Mode"') -Wait -PassThru -NoNewWindow
            if ($p.ExitCode -eq 0) { $ok = $true } else { Write-Log ("printui /ia 실패 코드 {0}" -f $p.ExitCode) 'WARN' }
        }
        $d = Get-ExactPrinterDriver -Names @($name)
        if (-not $d) { throw "드라이버 '$name' 등록 실패. INF 의 모델 이름과 드라이버 이름이 다르거나 서명 문제일 수 있습니다." }
        $script:ResolvedDriverName = $d.Name
        $script:State.created['driver'] = $d.Name
        "'$($d.Name)' v$($d.DriverVersion) 등록"
    }

    Invoke-Step 'port' '포트 준비' {
        if ($cfg.connection -eq 'network') {
            $ip = [string]$cfg.ip
            $portNo = [int]$(if ($cfg.port) { $cfg.port } else { 9100 })
            $proto = [string]$(if ($cfg.protocol) { $cfg.protocol } else { 'RAW' })
            $script:PortName = $(if ($cfg.port_name) { [string]$cfg.port_name } else { "IP_$ip" })
            $reach = Test-TcpPort -HostName $ip -Port $portNo
            if ($reach) { Write-Log "    IP 연결 확인: $ip`:$portNo 응답 있음" 'OK' }
            else { Write-Log "    IP 연결 확인: $ip`:$portNo 응답 없음 (프린터가 꺼져 있거나 아직 연결 전) - 포트와 프린터를 먼저 만듭니다" 'WARN' }
            $msg = Add-TcpIpPort -PortName $script:PortName -HostAddress $ip -PortNumber $portNo -Protocol $proto
            $script:State.created['port'] = $script:PortName
            return $msg
        }
        # USB
        $hwids = @($cfg.driver.hardware_ids | ForEach-Object { $_.ToUpper() })
        $tokens = @($cfg.model_tokens | ForEach-Object { $_.ToLower() })
        $devs = Get-UsbPrinters
        $presentDevs = @($devs | Where-Object { $_.Present })
        $match = $null
        foreach ($d in $presentDevs) {
            foreach ($h in $d.HardwareIds) { if ($h -and ($hwids -contains $h.ToUpper())) { $match = $d; break } }
            if ($match) { break }
        }
        if (-not $match -and $presentDevs.Count -eq 1) {
            $blob = (($presentDevs[0].HardwareIds -join ' ') + ' ' + $presentDevs[0].Description).ToLower() -replace '[\s\-_]', ''
            foreach ($t in $tokens) { if ($t -and $blob.Contains($t)) { $match = $presentDevs[0]; Write-Log '    USB 장치 HWID 가 INF 와 정확히 같지는 않지만 모델 토큰이 일치합니다.' 'WARN'; break } }
        }
        if ($match -and $match.Port) {
            $script:PortName = $match.Port
            $script:UsbInstance = $match.InstanceId
            return "USB 프린터 감지: $($match.Description) → 포트 $($match.Port)"
        }
        if ($presentDevs.Count -gt 0) {
            Write-Log ("    연결된 USB 프린터({0}대)가 이 드라이버의 HWID 와 일치하지 않습니다. 드라이버만 준비합니다." -f $presentDevs.Count) 'WARN'
        }
        $script:UsbPending = $true
        'USB 프린터가 아직 연결되지 않음 - 드라이버를 미리 설치하고, USB 연결 시 자동 등록되도록 준비'
    }

    Invoke-Step 'printer' '프린터 등록' {
        $name = Get-PrinterNameCurrent
        $drv = $(if ($script:ResolvedDriverName) { $script:ResolvedDriverName } else { Get-DriverName })
        if ($script:UsbPending) {
            return 'USB 연결 대기 - 프린터 연결 후 Windows 가 자동 등록합니다. 이름 변경은 이 프로그램을 -Action rename 으로 다시 실행하세요.'
        }
        $port = $script:PortName
        # USB: 이미 같은 포트에 자동 생성된 프린터가 있으면 그 개체를 재사용(이름/드라이버 맞춤)
        if ($cfg.connection -eq 'usb') {
            $onPort = Get-Printer -ErrorAction SilentlyContinue | Where-Object { $_.PortName -eq $port -and $_.Name -ne $name } | Select-Object -First 1
            if ($onPort -and -not (Get-Printer -Name $name -ErrorAction SilentlyContinue)) {
                if ($onPort.DriverName -ne $drv) { Set-Printer -Name $onPort.Name -DriverName $drv }
                Rename-Printer -Name $onPort.Name -NewName $name
                $script:State.created['printer'] = $name
                return "자동 생성된 프린터 '$($onPort.Name)' 을(를) '$name' 으로 정리"
            }
        }
        $existing = Get-Printer -Name $name -ErrorAction SilentlyContinue
        if ($existing) {
            Set-Printer -Name $name -DriverName $drv -PortName $port
            $script:State.created['printer'] = $name
            return "기존 프린터 '$name' 의 드라이버/포트 갱신"
        }
        Add-Printer -Name $name -DriverName $drv -PortName $port -ErrorAction Stop
        $script:State.created['printer'] = $name
        "'$name' 등록 (드라이버: $drv, 포트: $port)"
    }

    Invoke-Step 'name' '이름 적용' {
        if ($script:UsbPending) { return '생략(USB 연결 대기)' }
        $name = Get-PrinterNameCurrent
        $p = Get-Printer -Name $name -ErrorAction SilentlyContinue
        if (-not $p) { throw "프린터 '$name' 을(를) 찾을 수 없습니다." }
        if ($cfg.location) { try { Set-Printer -Name $name -Location ([string]$cfg.location) } catch { } }
        if ($cfg.comment) { try { Set-Printer -Name $name -Comment ([string]$cfg.comment) } catch { } }
        "'$name' 확인"
    }

    Invoke-Step 'default' '기본 프린터 설정' {
        if ($script:UsbPending) { return '생략(USB 연결 대기)' }
        if ($NoDefault -or -not $cfg.set_default) { return '생략(설정 안 함)' }
        Set-DefaultPrinterForUsers -Name (Get-PrinterNameCurrent)
        "'$(Get-PrinterNameCurrent)' 을(를) 기본 프린터로 지정"
    }

    Invoke-Step 'verify' '결과 확인' {
        if ($script:UsbPending) {
            $d = Get-ExactPrinterDriver -Names @((Get-DriverName))
            if (-not $d) { throw '드라이버가 등록되지 않았습니다.' }
            return "드라이버 '$($d.Name)' 준비 완료. USB 케이블을 연결하면 자동 등록됩니다."
        }
        $name = Get-PrinterNameCurrent
        $p = Get-Printer -Name $name -ErrorAction SilentlyContinue
        if (-not $p) { throw "Windows 프린터 목록에 '$name' 이(가) 없습니다." }
        Write-Host ''
        Write-Host ('    이름     : {0}' -f $p.Name)
        Write-Host ('    드라이버 : {0}' -f $p.DriverName)
        Write-Host ('    포트     : {0}' -f $p.PortName)
        Write-Host ('    상태     : {0}' -f $p.PrinterStatus)
        Write-Host ''
        "등록 확인: $($p.Name) / $($p.DriverName) / $($p.PortName)"
    }

    if (($TestPage -or $cfg.print_test_page) -and -not $script:UsbPending) {
        Invoke-Step 'testpage' '시험 페이지 출력' {
            $name = Get-PrinterNameCurrent
            $wp = Get-CimInstance Win32_Printer -Filter ("Name='{0}'" -f ($name -replace "'", "\'"))
            if (-not $wp) { throw '프린터 개체를 찾을 수 없습니다.' }
            $r = Invoke-CimMethod -InputObject $wp -MethodName PrintTestPage
            if ($r.ReturnValue -ne 0) { throw "PrintTestPage 반환값 $($r.ReturnValue)" }
            '시험 페이지를 스풀러에 보냈습니다.'
        }
    }
}

# ---------------------------------------------------------------------------
# 관리 기능
# ---------------------------------------------------------------------------
function Invoke-Status {
    $name = Get-PrinterNameCurrent
    $p = Get-Printer -Name $name -ErrorAction SilentlyContinue
    if (-not $p) { Write-Log "프린터 '$name' 이(가) 등록되어 있지 않습니다." 'WARN'; return 1 }
    $port = Get-PrinterPort -Name $p.PortName -ErrorAction SilentlyContinue
    $drv = Get-PrinterDriver -Name $p.DriverName -ErrorAction SilentlyContinue | Select-Object -First 1
    Write-Host ''
    Write-Host ('  이름     : {0}' -f $p.Name)
    Write-Host ('  드라이버 : {0} (v{1})' -f $p.DriverName, $drv.DriverVersion)
    Write-Host ('  포트     : {0}{1}' -f $p.PortName, $(if ($port.PrinterHostAddress) { " → $($port.PrinterHostAddress):$($port.PortNumber)" } else { '' }))
    Write-Host ('  상태     : {0}' -f $p.PrinterStatus)
    Write-Host ('  기본     : {0}' -f ((Get-CimInstance Win32_Printer -Filter ("Name='{0}'" -f ($name -replace "'", "\'"))).Default))
    Write-Host ''
    return 0
}

function Invoke-Rename {
    param([string]$To)
    if (-not $To) { $To = Read-Host '새 프린터 이름' }
    if (-not $To) { throw '새 이름이 비어 있습니다.' }
    $from = Get-PrinterNameCurrent
    Invoke-Step 'rename' "이름 변경: '$from' → '$To'" {
        if (-not (Get-Printer -Name $from -ErrorAction SilentlyContinue)) { throw "프린터 '$from' 이(가) 없습니다." }
        Rename-Printer -Name $from -NewName $To
        $script:State.printer_name = $To
        $script:State.created['printer'] = $To
        "'$To' 로 변경"
    }
}

function Invoke-SetIp {
    param([string]$NewIp)
    if (-not $NewIp) { $NewIp = Read-Host '새 IP 주소' }
    if ($NewIp -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "올바른 IPv4 주소가 아닙니다: $NewIp" }
    $name = Get-PrinterNameCurrent
    Invoke-Step 'setip' "IP 변경: $NewIp" {
        $p = Get-Printer -Name $name -ErrorAction Stop
        $portName = "IP_$NewIp"
        $msg = Add-TcpIpPort -PortName $portName -HostAddress $NewIp -PortNumber ([int]$(if ($script:Cfg.port) { $script:Cfg.port } else { 9100 }))
        Set-Printer -Name $name -PortName $portName
        $script:State.created['port'] = $portName
        "$msg, 프린터 포트를 $portName 으로 변경"
    }
}

function Invoke-Remove {
    $name = Get-PrinterNameCurrent
    Invoke-Step 'remove' "프린터 제거: '$name'" {
        $p = Get-Printer -Name $name -ErrorAction SilentlyContinue
        if (-not $p) { return '이미 없음' }
        $port = $p.PortName
        Remove-Printer -Name $name
        $others = Get-Printer -ErrorAction SilentlyContinue | Where-Object { $_.PortName -eq $port }
        if (-not $others -and $port -like 'IP_*') { try { Remove-PrinterPort -Name $port } catch { } }
        $script:State.created.Remove('printer') | Out-Null
        "'$name' 제거 (드라이버는 유지)"
    }
}

function Invoke-Menu {
    while ($true) {
        Write-Host ''
        Write-Host '  ===== 프린터 관리 메뉴 ====='
        Write-Host '  1) 상태 확인'
        Write-Host '  2) 설치 / 복구(실패 단계 재시도)'
        Write-Host '  3) 이름 변경'
        Write-Host '  4) IP 변경'
        Write-Host '  5) 시험 페이지'
        Write-Host '  6) 제거'
        Write-Host '  7) 제거 후 재설치'
        Write-Host '  0) 닫기'
        $sel = Read-Host '  선택'
        $script:Failed = $null
        switch ($sel) {
            '1' { Invoke-Status | Out-Null }
            '2' { $script:Resume = $true; Invoke-Install }
            '3' { Invoke-Rename }
            '4' { Invoke-SetIp }
            '5' { $script:TestPage = $true; Invoke-Step 'testpage' '시험 페이지' { $wp = Get-CimInstance Win32_Printer -Filter ("Name='{0}'" -f ((Get-PrinterNameCurrent) -replace "'", "\'")); (Invoke-CimMethod -InputObject $wp -MethodName PrintTestPage).ReturnValue } }
            '6' { Invoke-Remove }
            '7' { Invoke-Remove; $script:Failed = $null; $script:State.steps = @{}; Invoke-Install }
            '0' { return }
            default { }
        }
    }
}

# ---------------------------------------------------------------------------
# 진입
# ---------------------------------------------------------------------------
Write-Log ("Printer One-Click Installer  action={0}  package={1}" -f $Action, $script:PackageRoot)
$exit = 0
try {
    switch ($Action) {
        'install'   { Invoke-Install }
        'repair'    { $Resume = $true; Invoke-Install }
        'reinstall' { Invoke-Remove; $script:Failed = $null; $script:State.steps = @{}; Invoke-Install }
        'rename'    { Invoke-Rename -To $NewName }
        'setip'     { Invoke-SetIp -NewIp $Ip }
        'remove'    { Invoke-Remove }
        'status'    { $exit = Invoke-Status }
        'testpage'  { $TestPage = $true; Invoke-Step 'testpage' '시험 페이지' { $wp = Get-CimInstance Win32_Printer -Filter ("Name='{0}'" -f ((Get-PrinterNameCurrent) -replace "'", "\'")); (Invoke-CimMethod -InputObject $wp -MethodName PrintTestPage).ReturnValue } }
        'menu'      { Invoke-Menu }
    }
} catch {
    Write-Log ("치명적 오류: {0}" -f $_.Exception.Message) 'FAIL'
    $exit = 98
}
Save-State

Write-Host ''
if ($script:Failed) {
    Write-Host ('  ✖ 실패 단계 [{0}] {1}' -f $script:Failed.index, $script:Failed.title) -ForegroundColor Red
    Write-Host ('    원인: {0}' -f $script:Failed.error) -ForegroundColor Red
    Write-Host ('    로그: {0}' -f $script:LogFile) -ForegroundColor Yellow
    Write-Host '    같은 파일을 다시 실행하면 실패 단계부터 재시도합니다 (-Action repair).' -ForegroundColor Yellow
    $exit = 10 + $script:Failed.index
} elseif ($exit -eq 0 -and $Action -in 'install', 'repair', 'reinstall') {
    Write-Host ('  ✔ 완료: "{0}" 프린터를 사용할 수 있습니다.' -f (Get-PrinterNameCurrent)) -ForegroundColor Green
    Write-Host ('    로그: {0}' -f $script:LogFile) -ForegroundColor Gray
}
exit $exit
