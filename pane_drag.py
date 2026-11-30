"""Interactive divider preview. Keep the inspector's text widgets out of the pointer loop."""
import tkinter as tk

from PIL import Image, ImageGrab, ImageTk

from ui import window_handle


class PaneDrag:
    def __init__(self, app, event):
        self.pane = event.widget
        self.vertical = self.pane == app.left_pane
        outer = app.detail_pane
        self.w, self.h = outer.winfo_width(), outer.winfo_height()
        self.x, self.y = outer.winfo_rootx(), outer.winfo_rooty()
        self.sx, self.sy = outer.sashpos(0), app.left_pane.sashpos(0)
        self.dx = event.x_root - self.x - self.sx
        self.dy = event.y_root - self.y - self.sy
        self.offset = max(1, app.thumbs.winfo_rootx() - self.x - self.sx)
        self.gap_y = max(1, app.metadata_panel.winfo_rooty() - self.y - self.sy)
        self.header = max(1, app.preview.winfo_rooty() - self.y)
        if not (0 < self.sx < self.w-self.offset and 0 < self.sy < self.h-self.gap_y and self.header < self.sy):
            raise tk.TclError("Collapsed pane")
        owner = app.root
        full = ImageGrab.grab(window=window_handle(owner)).convert("RGB")
        x, y = self.x-owner.winfo_rootx(), self.y-owner.winfo_rooty()
        surface = full.crop((x,y,x+self.w,y+self.h))
        self.host = tk.Frame(app.detail, bg=app.p["line"], borderwidth=0)
        self.host.place(in_=outer, x=0, y=0, relwidth=1, relheight=1)
        self.host.lift()
        self.photos = []
        def region(box, bg):
            pic = ImageTk.PhotoImage(surface.crop(box), master=self.host)
            self.photos.append(pic)
            return tk.Label(self.host, image=pic, anchor="nw", bg=app.p[bg], bd=0, padx=0, pady=0,
                            highlightthickness=0, takefocus=False)
        self.preview = tk.Label(self.host, bg=app.p["preview"], bd=0, highlightthickness=0)
        self.title = region((0,0,self.sx,self.header), "panel")
        self.meta = region((0,self.sy+self.gap_y,self.sx,self.h), "panel")
        self.rail = region((self.sx+self.offset,0,self.w,self.h), "bg")
        self.view = app.viewer
        self.source = app.preview_image
        if self.source:
            ow,oh = self.source.size
            factor = min(1,960/ow,720/oh)
            if factor < 1:
                self.source = self.source.resize((max(1,round(ow*factor)),max(1,round(oh*factor))),
                                                 Image.Resampling.BILINEAR,reducing_gap=2)
        self.original = app.preview_image
        self.image_size = None
        self.job = None
        self.pane.grab_set()
        self.draw()

    def move(self, event):
        if self.vertical:
            self.sy = min(self.h-90, max(90, event.y_root-self.y-self.dy))
        else:
            self.sx = min(self.w-155, max(250, event.x_root-self.x-self.dx))
        if self.job is None:
            self.job = self.host.after_idle(self.draw)
        return "break"

    def draw(self):
        self.job = None
        w,h = self.sx, max(2,self.sy-self.header)
        self.title.place(x=0,y=0,width=w,height=self.header)
        self.preview.place(x=0,y=self.header,width=w,height=h)
        self.meta.place(x=0,y=self.sy+self.gap_y,width=w,height=max(1,self.h-self.sy-self.gap_y))
        self.rail.place(x=self.sx+self.offset,y=0,width=max(1,self.w-self.sx-self.offset),height=self.h)
        if self.source:
            crop,size,_ = self.view.tile(self.original,max(1,w-22),max(1,h-10))
            if (crop,size) != self.image_size:
                self.image_size = crop,size
                fx,fy = self.source.width/self.original.width,self.source.height/self.original.height
                box = (crop[0]*fx,crop[1]*fy,min(self.source.width,crop[2]*fx),min(self.source.height,crop[3]*fy))
                self.frame = ImageTk.PhotoImage(self.source.resize(size,Image.Resampling.BILINEAR,box=box),master=self.host)
                self.preview.configure(image=self.frame)

    def finish(self, commit):
        if self.job is not None:
            self.host.after_cancel(self.job)
        if self.pane.grab_current() == self.pane:
            self.pane.grab_release()
        if commit:
            self.pane.sashpos(0,self.sy if self.vertical else self.sx)
        self.host.destroy()
