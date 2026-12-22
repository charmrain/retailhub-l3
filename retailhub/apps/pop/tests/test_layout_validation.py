import copy
import pytest
from apps.pop import validation,render


def plan():
    return dict(source_cn="精选商品，2件折上8折",source_en="SELECTED ITEMS, BUY 2 GET EXTRA 20% OFF",
        pairs=[dict(cn="精选商品",en="SELECTED ITEMS",owner_id="g0"),dict(cn="2件折上8折",en="BUY 2 GET EXTRA 20% OFF",owner_id="g1")],
        groups=[dict(id="g0",cn="精选商品",en="SELECTED ITEMS"),dict(id="g1",cn="2件折上8折",en="BUY 2 GET EXTRA 20% OFF")],
        bounds_cm=[2.75,3.1,15.5,19.9],copy_top_cm=10,
        lines=[dict(text=t,top_cm=10+i,role='body',owner_id='g0' if i<2 else 'g1') for i,t in enumerate(['精选商品','SELECTED ITEMS','2件折上8折','BUY 2 GET EXTRA 20% OFF'])])


def shown(p):
    return render.RenderedLines([r['text'] for r in p['lines']], [dict(text=r['text'],x0=4,x1=17,y0=10+i,y1=10+i+.7) for i,r in enumerate(p['lines'])])


def test_input_plan_coverage_is_not_a_self_oracle():
    p=plan();assert validation.check_plan(p)==[]
    p['pairs'][1]['cn']='3件折上8折'
    assert validation.check_plan(p)
    p=plan();p['pairs'][1]['owner_id']='g0'
    assert validation.check_plan(p)


def test_actual_render_checks_exact_ordered_instances_and_bounds():
    p=plan();assert not validation.check_rendered(p,shown(p))
    image=shown(p);image.boxes[-1]['y1']=23.2
    assert any('bounds' in e for e in validation.check_rendered(p,image))
    image=shown(p);image.boxes[0]['text'],image.boxes[2]['text']=image.boxes[2]['text'],image.boxes[0]['text']
    assert validation.check_rendered(p,image)


def test_visible_unplanned_duplicate_or_extra_copy_is_not_ignored():
    p=plan();image=shown(p)
    image.boxes.append(dict(text='SELECTED ITEMS',x0=4,x1=17,y0=15,y1=15.7))
    assert 'render-duplicate' in validation.check_rendered(p,image)
    image=shown(p);image.boxes.append(dict(text='Unexpected text',x0=4,x1=17,y0=15,y1=15.7))
    assert 'render-unexpected' in validation.check_rendered(p,image)


def test_two_planned_lines_collapsed_to_one_fail_even_if_both_strings_exist():
    p=plan();image=shown(p)
    image.boxes[0]['text']+=' '+image.boxes[1]['text'];del image.boxes[1]
    assert validation.check_rendered(p,image)


def test_font_boxes_are_not_mistaken_for_actual_ink_overlap(tmp_path):
    from PIL import Image,ImageDraw
    p=plan();p['page_size_cm']=[21,29.7]
    background=tmp_path/'blank.png';picture=tmp_path/'actual.png'
    Image.new('RGB',(210,297),'white').save(background)
    image=Image.new('RGB',(210,297),'white');pen=ImageDraw.Draw(image)
    for i in range(4):pen.rectangle((40,102+i*10,170,106+i*10),fill='black')
    image.save(picture)
    rows=shown(p)
    for i,box in enumerate(rows.boxes):box['y0']=9.9+i;box['y1']=11.5+i
    assert 'render-overlap' in validation.check_rendered(p,rows)
    assert not validation.check_rendered(p,rows,picture=picture,blank=background)
    assert rows.ink_metrics['bounds_cm'][3]<23
    # If actual ink connects the rows, it must not be excused as font padding.
    pen.rectangle((40,102,170,136),fill='black');image.save(picture)
    assert 'render-overlap' in validation.check_rendered(p,rows,picture=picture,blank=background)


def test_blank_reference_can_be_generated_without_a_copy_page(tmp_path):
    from apps.pop.generator import build_deck
    from apps.pop.tests.samples import make_template
    from pptx import Presentation
    source=tmp_path/'template.pptx';source.write_bytes(make_template())
    target=tmp_path/'background.pptx'
    assert build_deck(source,[],target,blank=True)==[]
    assert len(Presentation(target).slides)==1
