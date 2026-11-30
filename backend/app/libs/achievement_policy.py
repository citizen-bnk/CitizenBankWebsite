"""Audience policy shared by listing and tests. Evidence notes are never public payloads."""
def visible_audiences(roles):
    audiences={'public','authenticated'}
    if set(roles)&{'super_admin','admin','back_office'}:
        return audiences|{'investors','board','staff'}
    if set(roles)&{'investor','shareholder'}:audiences.add('investors')
    if set(roles)&{'board_member','board_chair','board_secretary','director'}:audiences.add('board')
    if 'staff' in roles:audiences.add('staff')
    return audiences

PUBLIC_FIELDS={'id','title','description','achievement_date','category','image_url','display_order','is_published','visibility','date_precision'}
def audience_record(row):
    return {key:value for key,value in dict(row).items() if key in PUBLIC_FIELDS}
