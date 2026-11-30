"""Pointer-anchored image zoom with an output bitmap bounded by the viewport."""
import math


class Viewport:
    def __init__(self):
        self.reset()

    def reset(self):
        self.scale = None
        self.center = (.5, .5)
        self.anchor = None

    def geometry(self, image, w, h):
        iw, ih = image.size
        scale = self.scale if self.scale is not None else min(1, max(1,w-12)/iw, max(1,h-12)/ih)
        def origin(n, side, focus):
            length = n*scale
            return (side-length)/2 if length <= side else max(side-length, min(0, side/2-focus*length))
        return scale, origin(iw,w,self.center[0]), origin(ih,h,self.center[1])

    def zoom(self, image, w, h, x, y, delta):
        old, left, top = self.geometry(image,w,h)
        amount = max(-8,min(8,delta/120))
        self.scale = min(32, max(min(.01, old), old * 1.20**amount))
        self.center = (((x-left)/old-(x-w/2)/self.scale)/image.width,
                       ((y-top)/old-(y-h/2)/self.scale)/image.height)

    def start_pan(self, image, w, h, x, y):
        scale,left,top = self.geometry(image,w,h)
        self.anchor = (x,y,(w/2-left)/scale/image.width,(h/2-top)/scale/image.height)

    def pan(self, image, w, h, x, y):
        if self.anchor:
            sx,sy,cx,cy = self.anchor
            scale = self.geometry(image,w,h)[0]
            self.center = cx+(sx-x)/scale/image.width, cy+(sy-y)/scale/image.height

    def tile(self, image, w, h):
        scale,x,y = self.geometry(image,w,h)
        left,top = max(0,math.floor(-x/scale)),max(0,math.floor(-y/scale))
        right,bottom = min(image.width,math.ceil((w-x)/scale)),min(image.height,math.ceil((h-y)/scale))
        size = (max(1,round((right-left)*scale)),max(1,round((bottom-top)*scale)))
        return (left,top,right,bottom), size, (round(x+left*scale),round(y+top*scale))
