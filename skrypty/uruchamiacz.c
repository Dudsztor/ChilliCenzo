// ChilliCenzo.exe - uruchamiacz aplikacji (to samo co uruchom.bat, ale bez okna konsoli)
//
// 1. szuka srodowiska Pythona (.venv) w folderze, w ktorym lezy ten plik exe
// 2. jak go nie ma albo brakuje paczek: pyta o zgode i uruchamia instaluj.ps1 w widocznym oknie konsoli
// 3. startuje app.py bez okna konsoli; bledy startu trafiaja do logi\uruchomienie.log
//
// budowanie: python skrypty\zbuduj_exe.py
//   (gcc -O2 -static -municode -mwindows -finput-charset=UTF-8 -o ChilliCenzo.exe skrypty\uruchamiacz.c)

#include <windows.h>
#include <stdio.h>
#include <wchar.h>

#define TYTUL L"ChilliCenzo"
#define MAKS 32768

// paczki, bez ktorych aplikacja nie ruszy (ta sama lista co w uruchom.bat)
#define SPRAWDZENIE L"import PySide6, cv2, onnxruntime, faster_whisper, spacy, pl_core_news_lg, en_core_web_md"

static wchar_t folder[MAKS];
static wchar_t polecenie[MAKS];

static int istnieje(const wchar_t *sciezka) {
    DWORD atrybuty = GetFileAttributesW(sciezka);
    return atrybuty != INVALID_FILE_ATTRIBUTES && !(atrybuty & FILE_ATTRIBUTE_DIRECTORY);
}

static void komunikat(UINT ikona, const wchar_t *format, ...) {
    static wchar_t tekst[4096];
    va_list argumenty;
    va_start(argumenty, format);
    vswprintf(tekst, 4096, format, argumenty);
    va_end(argumenty);
    MessageBoxW(NULL, tekst, TYTUL, ikona | MB_OK);
}

// uruchamia polecenie i czeka na koniec; zwraca kod wyjscia albo -1, jak proces w ogole nie wystartowal
// wyjscie/bledy: uchwyty dla procesu (NULL = bez przekierowania)
static int uruchom(wchar_t *linia, DWORD flagi, HANDLE wyjscie, HANDLE bledy) {
    STARTUPINFOW start = {0};
    PROCESS_INFORMATION proces = {0};
    BOOL dziedzicz = FALSE;
    start.cb = sizeof(start);
    if (wyjscie || bledy) {
        start.dwFlags = STARTF_USESTDHANDLES;
        start.hStdInput = wyjscie;   // NUL (do odczytu i zapisu)
        start.hStdOutput = wyjscie;
        start.hStdError = bledy ? bledy : wyjscie;
        dziedzicz = TRUE;
    }
    if (!CreateProcessW(NULL, linia, NULL, NULL, dziedzicz, flagi, NULL, folder, &start, &proces))
        return -1;
    WaitForSingleObject(proces.hProcess, INFINITE);
    DWORD kod = 1;
    GetExitCodeProcess(proces.hProcess, &kod);
    CloseHandle(proces.hThread);
    CloseHandle(proces.hProcess);
    return (int)kod;
}

// plik otwarty tak, zeby proces potomny mogl go odziedziczyc
static HANDLE otworz(const wchar_t *sciezka, DWORD tworzenie) {
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE uchwyt = CreateFileW(sciezka, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                &sa, tworzenie, FILE_ATTRIBUTE_NORMAL, NULL);
    return uchwyt == INVALID_HANDLE_VALUE ? NULL : uchwyt;
}

// python.exe ze srodowiska aplikacji (kolejnosc jak w uruchom.bat); 0 = brak
static int znajdz_pythona(wchar_t *python) {
    static const wchar_t *miejsca[] = {L".venv\\Scripts\\python.exe", L"venv\\Scripts\\python.exe",
                                       L"..\\venv\\Scripts\\python.exe"};
    for (int i = 0; i < 3; i++) {
        swprintf(python, MAKS, L"%ls\\%ls", folder, miejsca[i]);
        if (istnieje(python))
            return 1;
    }
    return 0;
}

static int srodowisko_gotowe(const wchar_t *python, HANDLE nul) {
    swprintf(polecenie, MAKS, L"\"%ls\" -c \"%ls\"", python, SPRAWDZENIE);
    return uruchom(polecenie, CREATE_NO_WINDOW, nul, NULL) == 0;
}

int WINAPI wWinMain(HINSTANCE instancja, HINSTANCE poprzednia, PWSTR argumenty, int pokaz) {
    static wchar_t python[MAKS], sciezka[MAKS], system32[MAX_PATH];
    (void)instancja; (void)poprzednia; (void)pokaz;

    // folder programu = folder tego pliku exe
    DWORD dlugosc = GetModuleFileNameW(NULL, folder, MAKS);
    if (dlugosc == 0 || dlugosc >= MAKS)
        return 1;
    wchar_t *ukosnik = wcsrchr(folder, L'\\');
    if (ukosnik)
        *ukosnik = 0;
    SetCurrentDirectoryW(folder);

    swprintf(sciezka, MAKS, L"%ls\\app.py", folder);
    if (!istnieje(sciezka)) {
        komunikat(MB_ICONERROR, L"Nie znaleziono pliku app.py.\n\nChilliCenzo.exe musi leżeć w folderze programu "
                                L"(obok app.py i folderu chillicenzo).");
        return 1;
    }

    HANDLE nul = otworz(L"NUL", OPEN_EXISTING);

    if (!znajdz_pythona(python) || !srodowisko_gotowe(python, nul)) {
        // pierwsze uruchomienie albo niepelne srodowisko
        if (MessageBoxW(NULL,
                        L"Pierwsze uruchomienie: trzeba pobrać i zainstalować składniki programu "
                        L"(Python, biblioteki i modele AI, kilka GB).\n\n"
                        L"Potrwa to od kilku do kilkunastu minut i wymaga połączenia z internetem. "
                        L"Postęp będzie widoczny w oknie konsoli.\n\nKontynuować?",
                        TYTUL, MB_ICONQUESTION | MB_OKCANCEL) != IDOK)
            return 0;

        swprintf(sciezka, MAKS, L"%ls\\instaluj.ps1", folder);
        if (!istnieje(sciezka)) {
            komunikat(MB_ICONERROR, L"Nie znaleziono pliku instaluj.ps1 w folderze programu.");
            return 1;
        }
        GetSystemDirectoryW(system32, MAX_PATH);
        // po bledzie okno konsoli zostaje otwarte (pause), zeby dalo sie przeczytac komunikaty
        swprintf(polecenie, MAKS,
                 L"\"%ls\\cmd.exe\" /d /s /c \"title ChilliCenzo - instalacja & "
                 L"\"%ls\\WindowsPowerShell\\v1.0\\powershell.exe\" -NoProfile -ExecutionPolicy Bypass -File \"%ls\" "
                 L"|| (echo. & echo [ChilliCenzo] Instalacja nie powiodla sie. Sprawdz komunikaty powyzej. & pause & exit 1)\"",
                 system32, system32, sciezka);
        int kod = uruchom(polecenie, CREATE_NEW_CONSOLE, NULL, NULL);
        if (kod == -1) {
            komunikat(MB_ICONERROR, L"Nie udało się uruchomić instalacji (PowerShell).");
            return 1;
        }
        if (kod != 0)
            return 1;   // komunikaty byly w oknie konsoli
        if (!znajdz_pythona(python) || !srodowisko_gotowe(python, nul)) {
            komunikat(MB_ICONERROR, L"Instalacja zakończyła się, ale środowisko nadal jest niepełne.\n\n"
                                    L"Uruchom instaluj.ps1 w PowerShell i sprawdź komunikaty.");
            return 1;
        }
    }

    // start aplikacji: python.exe bez okna konsoli (nie pythonw.exe - aplikacja pisze logi na stdout,
    // a procesy brokera startuja z sys.executable); stdout do NUL, stderr do logi\uruchomienie.log
    swprintf(sciezka, MAKS, L"%ls\\logi", folder);
    CreateDirectoryW(sciezka, NULL);
    swprintf(sciezka, MAKS, L"%ls\\logi\\uruchomienie.log", folder);
    HANDLE bledy = otworz(sciezka, CREATE_ALWAYS);

    if (swprintf(polecenie, MAKS, L"\"%ls\" \"%ls\\app.py\" %ls", python, folder, argumenty ? argumenty : L"") < 0) {
        komunikat(MB_ICONERROR, L"Zbyt długa ścieżka albo lista argumentów.");
        return 1;
    }
    int kod = uruchom(polecenie, CREATE_NO_WINDOW, nul, bledy);
    if (kod == -1) {
        komunikat(MB_ICONERROR, L"Nie udało się uruchomić Pythona:\n%ls", python);
        return 1;
    }
    if (kod != 0)
        komunikat(MB_ICONERROR, L"Aplikacja zakończyła się błędem (kod %d).\n\nSzczegóły w plikach:\n"
                                L"%ls\\logi\\uruchomienie.log\n%ls\\logi\\chillicenzo.log", kod, folder, folder);
    return kod;
}
