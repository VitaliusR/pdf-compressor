/* Запускатель «Сжатие PDF» для Windows: стартует runtime\pythonw.exe app\pdf_compressor.py
   без окна консоли и передаёт аргументы (можно перетащить PDF-файлы на значок). */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

static const wchar_t *skip_arg0(const wchar_t *c) {
    if (*c == L'"') { c++; while (*c && *c != L'"') c++; if (*c) c++; }
    else { while (*c && *c != L' ' && *c != L'\t') c++; }
    while (*c == L' ' || *c == L'\t') c++;
    return c;
}

static int fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, L"\x0421\x0436\x0430\x0442\x0438\x0435 PDF", MB_ICONERROR | MB_OK);
    return 1;
}

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, LPWSTR lpCmd, int show) {
    static wchar_t dir[32768], py[33000], script[33000];
    (void)h; (void)p; (void)lpCmd; (void)show;
    DWORD n = GetModuleFileNameW(NULL, dir, 32768);
    if (!n || n >= 32768) return 1;
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;
    swprintf(py, 33000, L"%ls\\runtime\\pythonw.exe", dir);
    swprintf(script, 33000, L"%ls\\app\\pdf_compressor.py", dir);
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES ||
        GetFileAttributesW(script) == INVALID_FILE_ATTRIBUTES)
        return fail(L"\x041D\x0435 \x043D\x0430\x0439\x0434\x0435\x043D\x044B \x0444\x0430\x0439\x043B\x044B "
                    L"\x043F\x0440\x043E\x0433\x0440\x0430\x043C\x043C\x044B (\x043F\x0430\x043F\x043A\x0438 runtime \x0438 app).\n"
                    L"\x0420\x0430\x0441\x043F\x0430\x043A\x0443\x0439\x0442\x0435 \x0430\x0440\x0445\x0438\x0432 "
                    L"\x0446\x0435\x043B\x0438\x043A\x043E\x043C \x0438 \x0437\x0430\x043F\x0443\x0441\x043A\x0430\x0439\x0442\x0435 "
                    L"\x043F\x0440\x043E\x0433\x0440\x0430\x043C\x043C\x0443 \x0438\x0437 \x0440\x0430\x0441\x043F\x0430\x043A\x043E\x0432\x0430\x043D\x043D\x043E\x0439 \x043F\x0430\x043F\x043A\x0438.");
    /* не даём чужим настройкам Python сломать встроенный */
    SetEnvironmentVariableW(L"PYTHONHOME", NULL);
    SetEnvironmentVariableW(L"PYTHONPATH", NULL);
    const wchar_t *args = skip_arg0(GetCommandLineW());
    size_t len = wcslen(py) + wcslen(script) + wcslen(args) + 32;
    wchar_t *cmd = (wchar_t *)HeapAlloc(GetProcessHeap(), 0, len * sizeof(wchar_t));
    if (!cmd) return 1;
    swprintf(cmd, len, L"\"%ls\" -E -s \"%ls\" %ls", py, script, args);
    STARTUPINFOW si; PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si); si.cb = sizeof si;
    if (!CreateProcessW(py, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        wchar_t msg[256];
        swprintf(msg, 256, L"\x041D\x0435 \x0443\x0434\x0430\x043B\x043E\x0441\x044C \x0437\x0430\x043F\x0443\x0441\x0442\x0438\x0442\x044C "
                           L"\x043F\x0440\x043E\x0433\x0440\x0430\x043C\x043C\x0443 (\x043A\x043E\x0434 %lu).", GetLastError());
        return fail(msg);
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
