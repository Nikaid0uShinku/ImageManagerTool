#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <commctrl.h>
#include <shobjidl.h>

/* Windows 10 reserves a second strip above the Tk client when WS_THICKFRAME
   remains enabled. Extend only the client top, preserving native sizing. */
static LRESULT CALLBACK frame_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp,
                                    UINT_PTR id, DWORD_PTR data)
{
    if (msg == WM_GETMINMAXINFO) {
        LRESULT result = DefSubclassProc(hwnd, msg, wp, lp);
        MONITORINFO info = {sizeof(info)};
        if (GetMonitorInfoW(MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), &info)) {
            MINMAXINFO *limits = (MINMAXINFO *)lp;
            /* Match the window's monitor work area, including taskbars on any edge. */
            limits->ptMaxPosition.x = info.rcWork.left - info.rcMonitor.left;
            limits->ptMaxPosition.y = info.rcWork.top - info.rcMonitor.top;
            limits->ptMaxSize.x = info.rcWork.right - info.rcWork.left;
            limits->ptMaxSize.y = info.rcWork.bottom - info.rcWork.top;
        }
        return result;
    }
    if (msg == WM_NCCALCSIZE && (GetWindowLongPtrW(hwnd, GWL_STYLE) & WS_THICKFRAME)) {
        RECT *r = (RECT *)lp;
        LONG top = r->top;
        if (IsZoomed(hwnd)) {
            MONITORINFO info = {sizeof(info)};
            RECT client;
            if (GetMonitorInfoW(MonitorFromRect(r, MONITOR_DEFAULTTONEAREST), &info) &&
                IntersectRect(&client, r, &info.rcWork)) {
                *r = client;
                return 0;
            }
        }
        DefSubclassProc(hwnd, msg, wp, lp);
        r->top = top;
        return 0;
    }
    if (msg == WM_NCACTIVATE && !IsIconic(hwnd))
        return DefSubclassProc(hwnd, msg, wp, (LPARAM)-1);
    if (msg == WM_NCDESTROY) RemoveWindowSubclass(hwnd, frame_proc, id);
    return DefSubclassProc(hwnd, msg, wp, lp);
}

__declspec(dllexport) BOOL attach_frame(HWND hwnd)
{
    return SetWindowSubclass(hwnd, frame_proc, 1, 0);
}

__declspec(dllexport) BOOL media_poster(const wchar_t *path, int width, int height,
    BYTE *pixels, UINT capacity, int *out_width, int *out_height)
{
    static const IID image_factory_iid = { 0xbcc18b79, 0xba16, 0x442f,
        {0x80, 0xc4, 0x8a, 0x59, 0xc3, 0x0c, 0x46, 0x3b} };
    IShellItemImageFactory *factory = NULL;
    HBITMAP bitmap = NULL;
    BITMAP dimensions;
    BITMAPINFO info = {0};
    HDC dc;
    BOOL copied = FALSE;
    SIZE size = {width, height};
    HRESULT init = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    if (FAILED(init) && init != RPC_E_CHANGED_MODE) return FALSE;
    if (SUCCEEDED(SHCreateItemFromParsingName(path, NULL, &image_factory_iid, (void **)&factory))) {
        if (SUCCEEDED(IShellItemImageFactory_GetImage(factory, size, SIIGBF_THUMBNAILONLY, &bitmap)) &&
            GetObjectW(bitmap, sizeof(dimensions), &dimensions) && dimensions.bmWidth > 0 && dimensions.bmHeight > 0 &&
            (ULONGLONG)dimensions.bmWidth * dimensions.bmHeight * 4 <= capacity) {
            info.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            info.bmiHeader.biWidth = dimensions.bmWidth;
            info.bmiHeader.biHeight = -dimensions.bmHeight;
            info.bmiHeader.biPlanes = 1;
            info.bmiHeader.biBitCount = 32;
            dc = GetDC(NULL);
            if (dc) {
                copied = GetDIBits(dc, bitmap, 0, dimensions.bmHeight, pixels, &info, DIB_RGB_COLORS) == dimensions.bmHeight;
                ReleaseDC(NULL, dc);
            }
            if (copied) {
                *out_width = dimensions.bmWidth;
                *out_height = dimensions.bmHeight;
            }
        }
        if (bitmap) DeleteObject(bitmap);
        IShellItemImageFactory_Release(factory);
    }
    if (SUCCEEDED(init)) CoUninitialize();
    return copied;
}
