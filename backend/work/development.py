"""Server-owned offline development profiles; clients cannot choose arbitrary images."""
PROFILES={
 'core':{'label':'Core','overlay':False},
 'python':{'label':'Python','overlay':False},
 'cpp':{'label':'C/C++','overlay':True},
 'web':{'label':'Web','overlay':False},
 'gui':{'label':'Linux GUI (X11)','overlay':True},
 'documents':{'label':'Documents','overlay':False},
}
GUI_IMAGE='localhost/rigel-work-gui:v1'
def image_for(cfg,project):
    profile=(project.get('meta') or {}).get('development_profile','core')
    if profile not in PROFILES:raise ValueError('Unknown development profile')
    return GUI_IMAGE if PROFILES[profile]['overlay'] else cfg.work.container_image
