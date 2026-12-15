from enum import IntFlag

import comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0 as __wrapper_module__
from comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0 import (
    DISPPROPERTY, StdPicture, OLE_XPOS_CONTAINER, DISPMETHOD,
    FONTNAME, VARIANT_BOOL, StdFont, IDispatch, IUnknown, Library,
    FONTUNDERSCORE, GUID, OLE_XSIZE_CONTAINER, Monochrome,
    FONTSTRIKETHROUGH, _check_version, Picture, _lcid,
    OLE_YPOS_CONTAINER, IPicture, OLE_XPOS_PIXELS, OLE_YPOS_PIXELS,
    IFontEventsDisp, Color, Checked, OLE_YSIZE_CONTAINER,
    IEnumVARIANT, BSTR, Unchecked, FONTSIZE, COMMETHOD, typelib_path,
    Font, OLE_OPTEXCLUSIVE, OLE_YPOS_HIMETRIC, FONTITALIC, FONTBOLD,
    VgaColor, OLE_CANCELBOOL, OLE_YSIZE_HIMETRIC, FontEvents,
    OLE_XSIZE_PIXELS, dispid, CoClass, Default, EXCEPINFO,
    IPictureDisp, OLE_COLOR, IFont, DISPPARAMS, OLE_HANDLE, HRESULT,
    OLE_YSIZE_PIXELS, Gray, OLE_ENABLEDEFAULTBOOL, OLE_XPOS_HIMETRIC,
    IFontDisp, OLE_XSIZE_HIMETRIC
)


class OLE_TRISTATE(IntFlag):
    Unchecked = 0
    Checked = 1
    Gray = 2


class LoadPictureConstants(IntFlag):
    Default = 0
    Monochrome = 1
    VgaColor = 2
    Color = 4


__all__ = [
    'typelib_path', 'StdPicture', 'OLE_XPOS_CONTAINER', 'Font',
    'OLE_OPTEXCLUSIVE', 'FONTNAME', 'OLE_YPOS_HIMETRIC', 'StdFont',
    'FONTITALIC', 'Library', 'FONTUNDERSCORE', 'FONTBOLD', 'VgaColor',
    'OLE_CANCELBOOL', 'OLE_XSIZE_CONTAINER', 'Monochrome',
    'OLE_YSIZE_HIMETRIC', 'OLE_XSIZE_PIXELS', 'FONTSTRIKETHROUGH',
    'FontEvents', 'Picture', 'Default', 'LoadPictureConstants',
    'OLE_YPOS_CONTAINER', 'IPicture', 'OLE_XPOS_PIXELS',
    'OLE_YPOS_PIXELS', 'IPictureDisp', 'OLE_COLOR', 'IFont',
    'IFontEventsDisp', 'Color', 'OLE_TRISTATE', 'OLE_HANDLE',
    'Checked', 'OLE_YSIZE_CONTAINER', 'OLE_YSIZE_PIXELS', 'Gray',
    'OLE_ENABLEDEFAULTBOOL', 'OLE_XPOS_HIMETRIC', 'IFontDisp',
    'Unchecked', 'FONTSIZE', 'OLE_XSIZE_HIMETRIC'
]

