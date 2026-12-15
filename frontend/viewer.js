// Software Z buffer keeps selection IDs aligned with the OCCT face index, offline.
class PartViewer {
  constructor(canvas,label){
    this.canvas=canvas;this.ctx=canvas.getContext("2d");this.label=label;
    this.faces=[];this.ids=new Set();this.reset()
    const down=e=>{this.anchor=[e.clientX,e.clientY,this.yaw,this.pitch];canvas.setPointerCapture(e.pointerId)};
    canvas.onpointerdown=down;
    canvas.onpointermove=e=>{if(!this.anchor)return;let [a,b,y,p]=this.anchor;
      this.yaw=y+(e.clientX-a)*.012;this.pitch=p+(e.clientY-b)*.012;this.draw()};
    canvas.onpointercancel=()=>this.anchor=null;
    canvas.onpointerup=e=>{
      if(this.anchor&&Math.hypot(e.clientX-this.anchor[0],e.clientY-this.anchor[1])<4&&this.pick){
        const box=canvas.getBoundingClientRect(),i=Math.floor((e.clientX-box.x)*canvas.width/box.width),j=Math.floor((e.clientY-box.y)*canvas.height/box.height)
        const id=this.pick[j*canvas.width+i];this.select(id?[this.faces[id-1].id]:[])
      }this.anchor=null
    }
    canvas.onwheel=e=>{e.preventDefault();this.zoom=Math.min(8,Math.max(.25,this.zoom*Math.exp(-e.deltaY*.001)));this.draw()}
    new ResizeObserver(()=>this.draw()).observe(canvas)
  }
  reset(top=false){this.yaw=top?0:-.46;this.pitch=top?0:.92;this.zoom=1;this.draw()}
  select(ids){
    this.isolated=false;this.onselect?.(ids);this.ids=new Set(ids);this.label.textContent=ids.length?"关联面　"+ids.slice(0,5).join("  ")+(ids.length>5?" …":""):"拖动旋转　·　滚轮缩放　·　点击选面";this.draw()
  }
  load(data){
    this.faces=data.faces;this.sha=data.sha;this.pick=null
    let lo=[Infinity,Infinity,Infinity],hi=lo.map(x=>-x)
    for(const f of this.faces)for(const v of f.points)for(let k=0;k<3;k++){lo[k]=Math.min(lo[k],v[k]);hi[k]=Math.max(hi[k],v[k])}
    this.center=hi.map((x,k)=>(x+lo[k])/2);this.span=hi.map((x,k)=>x-lo[k]);this.select([]);this.reset()
  }
  draw(){if(!this.pending)this.pending=requestAnimationFrame(()=>{this.pending=null;this.render()})}
  render(){
    const cv=this.canvas,ratio=Math.min(1.75,window.devicePixelRatio||1,1500/cv.clientWidth)
    let w=cv.width=Math.round(cv.clientWidth*ratio),h=cv.height=Math.round(cv.clientHeight*ratio)
    if(!this.faces.length||!w||!h)return
    let im=this.ctx.createImageData(w,h),buf=im.data,depth=new Float32Array(w*h).fill(-Infinity)
    const pick=this.pick=new Int32Array(w*h),a=Math.cos(this.yaw),b=Math.sin(this.yaw),c=Math.cos(this.pitch),d=Math.sin(this.pitch)
    let X=0,Y=0,groups=[]
    for(const f of this.faces){
      if(this.isolated&&!this.ids.has(f.id)){groups.push(null);continue}
      let points=f.points.map(v=>{let x=v[0]-this.center[0],y=v[1]-this.center[1],z=v[2]-this.center[2],s=x*a-y*b,t=x*b+y*a
        let vert=-c*t-d*z; X=Math.max(X,Math.abs(s));Y=Math.max(Y,Math.abs(vert));return [s,vert,-d*t+c*z]})
      groups.push(points)
    }
    const factor=Math.min(.42*w/X,.337*h/Y)*this.zoom
    for(let j=0;j<this.faces.length;j++){
      let f=this.faces[j],on=this.ids.has(f.id)
      if(!groups[j])continue
      let pp=groups[j].map(([x,y,z])=>[x*factor+w/2,y*factor+h*.515,z*factor])
      for(let ids of f.triangles){
        const [x,y,z]=pp[ids[0]],[u,v,r]=pp[ids[1]],[s,t,q]=pp[ids[2]]
        let dx=u-x,dy=v-y,ex=s-x,ey=t-y,det=dx*ey-dy*ex
        if(Math.abs(det)<1e-8)continue
        let lx=Math.max(0,Math.floor(Math.min(x,u,s))),hx=Math.min(w-1,Math.ceil(Math.max(x,u,s)))
        let ly=Math.max(0,Math.floor(Math.min(y,v,t))),hy=Math.min(h-1,Math.ceil(Math.max(y,v,t)))
        let nx=dy*(q-z)-(r-z)*ey,ny=(r-z)*ex-dx*(q-z)
        let light=.48+.52*Math.abs((det*.84-nx*.3-ny*.44)/Math.hypot(nx,ny,det))
        let rgb=(on?[255,149,53]:[165,202,239]).map(q=>q*light)
        for(let py=ly;py<=hy;py++){
          let pos=py*w+lx,yy=py+.5-y
          for(let px=lx;px<=hx;px++,pos++){
            let xx=px+.5-x,k=(xx*ey-yy*ex)/det,l=(dx*yy-dy*xx)/det
            if(k<0||l<0||k+l>1)continue
            const height=z+k*(r-z)+l*(q-z)
            if(height<=depth[pos])continue
            pick[pos]=j+1;depth[pos]=height
            let idx=pos*4;buf[idx]=rgb[0];buf[idx+1]=rgb[1];buf[idx+2]=rgb[2];buf[idx+3]=255
          }
        }
      }
    }
    for(let m=w;m<pick.length;m++)if(pick[m]&&(pick[m]!=pick[m-1]||pick[m]!=pick[m-w])){
      let idx=m*4;for(let n=0;n<3;n++)buf[idx+n]*=.53
    }
    this.ctx.putImageData(im,0,0)
  }
}
